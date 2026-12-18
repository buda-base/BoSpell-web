"""Model pre-compute: fill each segment's model suggestion at upload time.

TICKET 03. The weak model runs ONCE, when a document is uploaded, as a
background task — never per-segment during review. Each segment's
``tispell_output`` (the suggestion), ``confidence`` and ``model_version`` are
filled by running the :class:`~tispell.corrector.Corrector` seam over its
``original_text``. Review then reads those pre-computed fields straight from
the database, so it is instant and the remote model is never called live.

Lifecycle (``documents.status``)::

    new  --(background)-->  processing  -->  ready
                                   \\-->  failed   (corrector errored)

Re-scoring is safe to run again: it only (re)fills segments that have NO review
yet. A segment that any annotator has already reviewed is left untouched, so
human labels are never clobbered by a later model run.

The scoring helpers take an open :class:`~sqlalchemy.orm.Session` and do NOT
commit — the caller owns the transaction. :func:`run_precompute` is the
background entry point: it owns its own short transactions because the HTTP
request's session is already closed by the time it runs.
"""
from __future__ import annotations

import logging
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import List, Optional, Tuple

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from .corrector import Corrector
from .db.engine import session_scope
from .db.models import Document, Review, Segment

log = logging.getLogger("tispell.precompute")

# Document statuses this module drives (subset of models.DOCUMENT_STATUSES).
STATUS_PROCESSING = "processing"
STATUS_READY = "ready"
STATUS_FAILED = "failed"

# Score in small batches, committing after each, so the review screen can reveal
# suggestions progressively (Grammarly-style) instead of waiting for the whole
# document. The first batch lands fast; the rest stream in behind the reader.
PRECOMPUTE_BATCH = 20


def _segment_has_review(session: Session, segment_id: int) -> bool:
    """True if any annotator has already reviewed this segment.

    Reviews are append-only (many per segment), so the mere existence of one
    row means the segment carries human judgement and must not be overwritten.
    """
    return session.execute(
        select(Review.id).where(Review.segment_id == segment_id).limit(1)
    ).first() is not None


def score_document(session: Session, document: Document,
                   corrector: Corrector) -> int:
    """Fill model fields for every not-yet-reviewed segment of ``document``.

    Runs the corrector over each segment's ``original_text`` and stores the
    suggestion, confidence and model version. Segments that already have a
    review are skipped (their human-touched fields are preserved). Returns the
    number of segments scored. Caller owns the transaction (no commit here).
    """
    model_version = getattr(corrector, "model_version", None)
    segments = session.execute(
        select(Segment)
        .where(Segment.document_id == document.id)
        .order_by(Segment.index)
    ).scalars().all()

    scored = 0
    for segment in segments:
        if _segment_has_review(session, segment.id):
            continue
        result = corrector.correct(segment.original_text)
        segment.tispell_output = result["corrected_text"]
        segment.confidence = result["confidence"]
        segment.model_version = model_version
        segment.stage_outputs = result.get("stage_outputs")
        segment.scored_at = datetime.utcnow()
        scored += 1
    return scored


def _correct_all(corrector: Corrector, texts, priors=None):
    """Correct ``texts`` in order, up to ``corrector.max_parallel`` at a time.

    Only the network calls run in threads; the database is touched by the
    caller afterwards, on its own thread. Results come back in input order. If
    any call fails, the error is raised (the batch is not stored) exactly as
    with one-at-a-time scoring.
    """
    def one(i):
        # A sentence the pre-pass already did carries its result as ``prior``,
        # so those steps are not run again.
        prior = priors[i] if priors else None
        if prior is not None:
            return corrector.correct(texts[i], prior=prior)
        return corrector.correct(texts[i])

    workers = max(1, int(getattr(corrector, "max_parallel", 1) or 1))
    if workers == 1 or len(texts) < 2:
        return [one(i) for i in range(len(texts))]
    with ThreadPoolExecutor(max_workers=min(workers, len(texts)),
                            thread_name_prefix="score") as pool:
        return list(pool.map(one, range(len(texts))))


def _score_one_batch(session: Session, document_id: int,
                     corrector: Corrector, batch_size: int) -> int:
    """Score the next ``batch_size`` not-yet-scored, not-yet-reviewed segments.

    Returns how many were scored this call (0 means nothing is left to do).
    Caller owns the transaction. Reviewed segments are excluded in SQL so a
    document whose remaining unscored segments are all reviewed terminates
    cleanly instead of re-selecting them forever.
    """
    reviewed = select(Review.id).where(Review.segment_id == Segment.id).exists()
    # Sentences from where the reader is go first (then the rest, in order), so
    # jumping to page 500 of a book does not mean waiting for pages 1-499.
    focus = get_focus(document_id)
    order = ((case((Segment.index >= focus, 0), else_=1), Segment.index)
             if focus else (Segment.index,))
    batch = session.execute(
        select(Segment)
        .where(Segment.document_id == document_id)
        .where(Segment.model_version.is_(None))
        .where(~reviewed)
        .order_by(*order)
        .limit(batch_size)
    ).scalars().all()
    if not batch:
        return 0
    model_version = getattr(corrector, "model_version", None)
    priors = [segment.stage_outputs
              if (segment.stage_outputs or {}).get("partial") else None
              for segment in batch]
    results = _correct_all(corrector, [segment.original_text for segment in batch],
                           priors)
    now = datetime.utcnow()
    for segment, result in zip(batch, results):
        segment.tispell_output = result["corrected_text"]
        segment.confidence = result["confidence"]
        segment.model_version = model_version
        segment.stage_outputs = result.get("stage_outputs")
        segment.scored_at = now
    return len(batch)


# How many sentences the pre-pass (the steps before the model: abbreviation,
# variants) does per round. They are fast and free, so they run well ahead of
# the model and their colours spread over a whole book early.
PRE_BATCH = 200


def _pre_targets(session: Session, document_id: int,
                 batch_size: int = PRE_BATCH) -> List[Tuple[int, str]]:
    """``(id, text)`` of the next ``batch_size`` sentences nobody has touched,
    starting at the reader's place."""
    reviewed = select(Review.id).where(Review.segment_id == Segment.id).exists()
    focus = get_focus(document_id)
    order = ((case((Segment.index >= focus, 0), else_=1), Segment.index)
             if focus else (Segment.index,))
    return [tuple(r) for r in session.execute(
        select(Segment.id, Segment.original_text)
        .where(Segment.document_id == document_id)
        .where(Segment.model_version.is_(None))
        .where(Segment.tispell_output.is_(None))
        .where(~reviewed)
        .order_by(*order)
        .limit(batch_size)
    ).all()]


def _pre_save(session: Session, segment_id: int, result: dict, now) -> None:
    # The model may have finished this sentence meanwhile (it runs at the same
    # time): only write if it is still untouched, never over a result.
    session.execute(
        update(Segment)
        .where(Segment.id == segment_id,
               Segment.model_version.is_(None),
               Segment.tispell_output.is_(None))
        .values(tispell_output=result["corrected_text"],
                stage_outputs=result.get("stage_outputs"),
                scored_at=now)
        .execution_options(synchronize_session=False))


def _pre_one_batch(session: Session, document_id: int, corrector: Corrector,
                   batch_size: int = PRE_BATCH) -> int:
    """Run only the steps before the model (abbreviation, variants) on the next
    ``batch_size`` untouched sentences, in one session. Stores a ``partial``
    result (``model_version`` stays empty, so the model still checks them).
    0 when there is nothing to do or the corrector has no such steps."""
    pre = getattr(corrector, "pre", None)
    if pre is None or not getattr(corrector, "pre_steps", None):
        return 0
    targets = _pre_targets(session, document_id, batch_size)
    now = datetime.utcnow()
    for seg_id, text in targets:
        _pre_save(session, seg_id, pre(text), now)
    return len(targets)


class _PreWorker:
    """Runs the steps before the model (abbreviation, variants) in a thread,
    ahead of the model. It never touches the database: the scoring loop hands
    it sentences and saves what it finished between model batches, so only one
    thread ever writes."""

    def __init__(self, corrector: Corrector) -> None:
        self.corrector = corrector
        self.inbox: "queue.Queue" = queue.Queue()
        self.outbox: "queue.Queue" = queue.Queue()
        self.pending: set = set()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="pre-pass", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while not self.stop.is_set():
            try:
                seg_id, text = self.inbox.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.outbox.put((seg_id, self.corrector.pre(text)))
            except Exception:  # noqa: BLE001 - only a head start; the model still does it
                log.exception("pre-pass: sentence %s skipped", seg_id)
                self.outbox.put((seg_id, None))

    def save_and_refill(self, session: Session, document_id: int) -> None:
        """Save finished results (never over the model's), then hand over the
        next stretch from the reader's place when the queue runs low."""
        now = datetime.utcnow()
        while True:
            try:
                seg_id, result = self.outbox.get_nowait()
            except queue.Empty:
                break
            self.pending.discard(seg_id)
            if result is not None:
                _pre_save(session, seg_id, result, now)
        if len(self.pending) < PRE_BATCH // 2:
            for seg_id, text in _pre_targets(session, document_id,
                                             PRE_BATCH + len(self.pending)):
                if seg_id not in self.pending:
                    self.pending.add(seg_id)
                    self.inbox.put((seg_id, text))

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=30)


# Where each document's reader is (segment index), so scoring can go there
# next. In memory: it is only a hint, and scoring runs in this same process.
_focus = {}
_focus_lock = threading.Lock()


def set_focus(document_id: int, index: int) -> None:
    with _focus_lock:
        _focus[document_id] = max(0, int(index))


def get_focus(document_id: int) -> int:
    with _focus_lock:
        return _focus.get(document_id, 0)


def run_precompute(session_factory: sessionmaker, corrector: Corrector,
                   document_id: int, batch_size: int = PRECOMPUTE_BATCH) -> None:
    """Background entry point: score a document in batches and mark it ready.

    Opens its own transactions. Moves the document ``new -> processing -> ready``
    (or ``-> failed`` if the corrector raises). Unknown ``document_id`` is a
    no-op. Safe to call again to re-score (only unreviewed segments are filled).

    Scoring is committed one ``batch_size`` chunk at a time so the review screen
    can reveal suggestions progressively: the first batch lands fast and the
    reader starts while the rest stream in behind them.
    """
    with session_scope(session_factory) as session:
        document = session.get(Document, document_id)
        if document is None:
            log.warning("precompute: document %s not found", document_id)
            return
        document.status = STATUS_PROCESSING
        document.status_detail = None

    # The fast steps (abbreviation, variants) spread over the book in their own
    # thread while the model works through it 20 at a time.
    pre_worker = (_PreWorker(corrector)
                  if getattr(corrector, "pre_steps", None)
                  and getattr(corrector, "pre", None) else None)
    try:
        total = 0
        while True:
            with session_scope(session_factory) as session:
                document = session.get(Document, document_id)
                if document is None:  # pragma: no cover - deleted mid-flight
                    return
                scored = _score_one_batch(
                    session, document_id, corrector, batch_size)
            if scored == 0:
                break
            if pre_worker is not None:
                with session_scope(session_factory) as session:
                    pre_worker.save_and_refill(session, document_id)
            total += scored
        with session_scope(session_factory) as session:
            document = session.get(Document, document_id)
            if document is not None:
                document.status = STATUS_READY
        log.info("precompute: document %s scored %d segment(s) -> ready",
                 document_id, total)
    except Exception as exc:  # noqa: BLE001 - background task must not crash silently
        log.exception("precompute: scoring document %s failed", document_id)
        with session_scope(session_factory) as session:
            document = session.get(Document, document_id)
            if document is not None:
                document.status = STATUS_FAILED
                # Keep the reason (e.g. a BoOrtho error) so the UI can show it.
                document.status_detail = ("%s: %s" % (type(exc).__name__, exc))[:2000]
    finally:
        # The model has done every sentence (or failed): the head start is moot.
        if pre_worker is not None:
            pre_worker.close()


# Statuses that mean "scoring started but never finished". A document is left
# in one of these when the process stops mid-run (a redeploy, a crash, the free
# host sleeping), because scoring runs in the web process and nothing else
# picks it up.
UNFINISHED_STATUSES = ("new", STATUS_PROCESSING)


def unfinished_document_ids(session: Session) -> list:
    """Ids of documents whose scoring was never finished, oldest first."""
    return list(session.execute(
        select(Document.id)
        .where(Document.status.in_(UNFINISHED_STATUSES))
        .order_by(Document.id)
    ).scalars().all())


def resume_unfinished(session_factory: sessionmaker, corrector: Corrector,
                      document_ids: Optional[list] = None,
                      batch_size: int = PRECOMPUTE_BATCH) -> list:
    """Finish scoring documents a previous process left half-done.

    Safe because :func:`run_precompute` only scores segments that are not yet
    scored (and not reviewed): already-scored work is kept, nothing is redone.
    One document at a time, so a restart never floods the model. Returns the
    ids it ran. A failure on one document marks only that one ``failed``.
    """
    if document_ids is None:
        with session_scope(session_factory) as session:
            document_ids = unfinished_document_ids(session)
    for document_id in document_ids:
        log.info("precompute: resuming unfinished document %s", document_id)
        run_precompute(session_factory, corrector, document_id, batch_size)
    return list(document_ids)


def scored_segment_count(session: Session, document_id: int) -> int:
    """How many of a document's segments carry a model suggestion."""
    return int(session.execute(
        select(func.count(Segment.id))
        .where(Segment.document_id == document_id)
        .where(Segment.model_version.is_not(None))
    ).scalar_one())
