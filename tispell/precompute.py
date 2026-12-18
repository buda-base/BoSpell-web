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
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from sqlalchemy import func, select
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
        scored += 1
    return scored


def _correct_all(corrector: Corrector, texts):
    """Correct ``texts`` in order, up to ``corrector.max_parallel`` at a time.

    Only the network calls run in threads; the database is touched by the
    caller afterwards, on its own thread. Results come back in input order. If
    any call fails, the error is raised (the batch is not stored) exactly as
    with one-at-a-time scoring.
    """
    workers = max(1, int(getattr(corrector, "max_parallel", 1) or 1))
    if workers == 1 or len(texts) < 2:
        return [corrector.correct(t) for t in texts]
    with ThreadPoolExecutor(max_workers=min(workers, len(texts)),
                            thread_name_prefix="score") as pool:
        return list(pool.map(corrector.correct, texts))


def _score_one_batch(session: Session, document_id: int,
                     corrector: Corrector, batch_size: int) -> int:
    """Score the next ``batch_size`` not-yet-scored, not-yet-reviewed segments.

    Returns how many were scored this call (0 means nothing is left to do).
    Caller owns the transaction. Reviewed segments are excluded in SQL so a
    document whose remaining unscored segments are all reviewed terminates
    cleanly instead of re-selecting them forever.
    """
    reviewed = select(Review.id).where(Review.segment_id == Segment.id).exists()
    batch = session.execute(
        select(Segment)
        .where(Segment.document_id == document_id)
        .where(Segment.model_version.is_(None))
        .where(~reviewed)
        .order_by(Segment.index)
        .limit(batch_size)
    ).scalars().all()
    if not batch:
        return 0
    model_version = getattr(corrector, "model_version", None)
    results = _correct_all(corrector, [segment.original_text for segment in batch])
    for segment, result in zip(batch, results):
        segment.tispell_output = result["corrected_text"]
        segment.confidence = result["confidence"]
        segment.model_version = model_version
        segment.stage_outputs = result.get("stage_outputs")
    return len(batch)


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
