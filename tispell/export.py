"""Recombine & export (ticket 06): the two outputs the platform produces.

* :func:`recombined_text` stitches a document back together from its segments'
  golden ``final_text`` (the caller's latest review per segment, falling back to
  the original for any segment not yet reviewed), in index order. Because the
  segments partition the source text exactly, this yields the fully corrected
  document.
* :func:`export_rows` yields the reviewed segments as portable records — one per
  segment — for a JSONL training-data export. It **includes kept-original
  (no-change) rows** and **excludes flagged** segments.

In the private model each user owns and reviews their own documents, so both are
scoped to the owner (``reviewer_id``) rather than a shared admin pool.
"""
from __future__ import annotations

import difflib
import re
from typing import Iterable, List

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import Document, Review, Segment, User
from .reviews import latest_review_for
from .suggestions import record_key, resolve_suggestions


def recombined_text(session: Session, document_id: int, reviewer_id: int) -> str:
    """The document rebuilt from each segment's golden text, in index order.

    Uses the reviewer's latest review per segment; a segment with no review
    falls back to its original text, so a partially-reviewed document still
    recombines into complete text.
    """
    segments = session.execute(
        select(Segment).where(Segment.document_id == document_id)
        .order_by(Segment.index)).scalars().all()
    pieces: List[str] = []
    for seg in segments:
        review = latest_review_for(session, seg.id, reviewer_id)
        pieces.append(review.final_text if review is not None else seg.original_text)
    return "".join(pieces)


def byt5_input_of(seg: Segment) -> str:
    """The text byT5 was given for ``seg`` (raw text if there is no audit trail)."""
    so = seg.stage_outputs or {}
    seen = so.get("byt5_input")
    return seen if seen is not None else seg.original_text


_TOKEN_RE = re.compile(r"[^་།\s]+|[་།\s]")


def _step_changes(before: str, after: str) -> List[dict]:
    """Syllable-level edits a step made, as {old, new} pairs."""
    a, b = _TOKEN_RE.findall(before), _TOKEN_RE.findall(after)
    out = []
    for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(
            None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            out.append({"old": "".join(a[a1:a2]), "new": "".join(b[b1:b2])})
    return out


def _form_in_final(form: str, final_text: str) -> bool:
    return bool(form) and form in final_text


def export_step_feedback(session: Session) -> List[dict]:
    """Per-step reviewer feedback: one row per change a pipeline step made or suggested.

    * Steps that ran through **BoOrtho** carry a real change log, so each row is
      one BoOrtho record (``id``, ``replacement_type``, ``entry`` = the lexicon
      row or ``{"group": ...}``, ``source``, ``target``, ``status``
      applied/suggested, ``builds_on``).
    * Steps without a change log (the byT5 model; segments scored before BoOrtho)
      fall back to a syllable-level diff of the step's input vs output.

    ``reviewer_outcome`` (suggested records only) says what the reviewer did with
    the one-click suggestion: ``accepted`` (clicked it), ``typed_other`` (typed
    a different spelling at that word), ``ignored`` (it was offered and left
    alone) or ``not_offered`` (it could not be placed cleanly, or the word had
    already been changed, so there was nothing to click). ``record_key`` is
    ``<step>:<record id>``: BoOrtho numbers records per call, so ``id`` alone
    repeats across steps.

    ``retained_in_final`` is a heuristic on the reviewer's final text: for an
    *applied* record it says the target form is still there (the reviewer kept
    the change); for a *suggested* record (never applied) it says the target
    form is there (the reviewer adopted the suggestion). It looks for the string,
    not the position, so a form that also occurs elsewhere can read as kept.
    ``start``/``end`` are offsets into THAT step's input (the previous stage's
    output), as BoOrtho reports them.
    """
    reviews = session.execute(
        select(Review).order_by(Review.segment_id, Review.reviewer_id, Review.id)
    ).scalars().all()
    latest: dict = {}
    for review in reviews:
        latest[(review.segment_id, review.reviewer_id)] = review
    seg_ids = {sid for (sid, _) in latest}
    segments = {
        s.id: s for s in session.execute(
            select(Segment).where(Segment.id.in_(seg_ids))).scalars().all()
    } if seg_ids else {}

    rows: List[dict] = []
    for (sid, rid), review in latest.items():
        seg = segments.get(sid)
        if review.flagged or seg is None or not seg.stage_outputs:
            continue
        base = {
            "segment_id": sid,
            "document_id": seg.document_id,
            "reviewer_id": rid,
            "action": review.action,
            "model_version": seg.model_version,
            "boortho_version": seg.stage_outputs.get("boortho_version"),
        }
        previous = seg.original_text
        # Suggestions the reviewer could actually click (the rest were never
        # offered: located nowhere cleanly, or the word was already changed).
        offered = {s["key"] for s in resolve_suggestions(
            seg.original_text, seg.stage_outputs)}
        acted = {f["key"]: f["outcome"] for f in (review.suggestion_feedback or [])}
        for stage in seg.stage_outputs.get("stages", []):
            output = stage["output"]
            if "change_log" in stage:
                for rec in stage["change_log"]:
                    key = record_key(stage["step"], rec["id"])
                    outcome = None
                    if rec["status"] == "suggested":
                        outcome = (acted.get(key, "ignored") if key in offered
                                   else "not_offered")
                    rows.append({
                        **base,
                        "step": stage["step"],
                        "record_id": rec["id"],
                        # BoOrtho's ids restart every call, so step+id is the key.
                        "record_key": key,
                        "reviewer_outcome": outcome,
                        "replacement_type": rec["replacement_type"],
                        "entry": rec["entry"],
                        "start": rec["start"],
                        "end": rec["end"],
                        "source": rec["source"],
                        "target": rec["target"],
                        "status": rec["status"],
                        "builds_on": rec.get("builds_on"),
                        "retained_in_final": _form_in_final(
                            rec["target"], review.final_text),
                    })
            elif output != previous:
                for ch in _step_changes(previous, output):
                    kept = (ch["new"] in review.final_text if ch["new"]
                            else ch["old"] not in review.final_text)
                    rows.append({
                        **base,
                        "step": stage["step"],
                        "source": ch["old"],
                        "target": ch["new"],
                        "status": "applied",
                        "retained_in_final": kept,
                    })
            previous = output
    rows.sort(key=lambda r: (r["document_id"], r["segment_id"], r["reviewer_id"],
                             r["step"], r.get("record_id") or 0))
    return rows


def export_rows(session: Session, document_ids: Iterable[int],
                reviewer_id: int) -> List[dict]:
    """Reviewed segments across ``document_ids`` as export records.

    One record per segment that has a review by ``reviewer_id``, ordered by
    document then index. Flagged segments are excluded; kept-original (action
    ``reject``) rows are kept — a no-change review is still training signal.
    """
    ids = list(document_ids)
    if not ids:
        return []
    segments = session.execute(
        select(Segment).where(Segment.document_id.in_(ids))
        .order_by(Segment.document_id, Segment.index)).scalars().all()
    rows: List[dict] = []
    for seg in segments:
        review = latest_review_for(session, seg.id, reviewer_id)
        if review is None or review.flagged:
            continue
        rows.append({
            "segment_id": seg.id,
            "document_id": seg.document_id,
            "original_text": seg.original_text,
            # The text byT5 actually saw (after the pre-model normalisation
            # steps). Train byT5 on byt5_input -> final_text. Falls back to the
            # raw text for segments scored before the pipeline existed.
            "byt5_input": byt5_input_of(seg),
            "model_suggestion": seg.tispell_output,
            "final_text": review.final_text,
            "action": review.action,
            "was_human_edited": review.was_human_edited,
            # Per-label breakdown: which parts were model-accepted, kept as an
            # overcorrection, or caught/overridden by the human. None for an
            # older review saved before provenance was recorded.
            "provenance": review.edit_spans,
            "model_version": review.model_version,
        })
    return rows


def export_training_corpus(session: Session) -> List[dict]:
    """The whole annotated corpus — every reviewer's latest non-flagged review
    of every segment, across all documents and all users.

    This is the admin-only training set for byT5: unlike :func:`export_rows`
    (scoped to one owner), it pools every annotator, keeping one record per
    (segment, reviewer) so multi-annotator agreement is preserved downstream.
    Records carry the reviewer's identity and are ordered by document, segment
    then reviewer for stable, diffable output.
    """
    reviews = session.execute(
        select(Review).order_by(
            Review.segment_id, Review.reviewer_id, Review.id)
    ).scalars().all()
    # Append-only history: a later id is a revisit, so keep the last per key.
    latest: dict = {}
    for review in reviews:
        latest[(review.segment_id, review.reviewer_id)] = review

    seg_ids = {sid for (sid, _) in latest}
    reviewer_ids = {rid for (_, rid) in latest}
    segments = {
        s.id: s for s in session.execute(
            select(Segment).where(Segment.id.in_(seg_ids))).scalars().all()
    } if seg_ids else {}
    emails = {
        u.id: u.email for u in session.execute(
            select(User).where(User.id.in_(reviewer_ids))).scalars().all()
    } if reviewer_ids else {}

    rows: List[dict] = []
    for (sid, rid), review in latest.items():
        if review.flagged:
            continue
        seg = segments.get(sid)
        if seg is None:  # pragma: no cover - segment deleted mid-flight
            continue
        rows.append({
            "segment_id": sid,
            "document_id": seg.document_id,
            "reviewer_id": rid,
            "reviewer_email": emails.get(rid),
            "original_text": seg.original_text,
            # The text byT5 actually saw (after the pre-model normalisation
            # steps). Train byT5 on byt5_input -> final_text. Falls back to the
            # raw text for segments scored before the pipeline existed.
            "byt5_input": byt5_input_of(seg),
            "model_suggestion": seg.tispell_output,
            "final_text": review.final_text,
            "action": review.action,
            "was_human_edited": review.was_human_edited,
            # Per-label breakdown (see export_rows). None for pre-provenance rows.
            "provenance": review.edit_spans,
            "model_version": review.model_version,
        })
    rows.sort(key=lambda r: (r["document_id"], r["segment_id"], r["reviewer_id"]))
    return rows


def training_corpus_stats(session: Session) -> dict:
    """Headline counts for the admin page plus a per-annotator breakdown."""
    rows = export_training_corpus(session)

    by: dict = {}
    for r in rows:
        b = by.setdefault(r["reviewer_id"], {
            "reviewer_id": r["reviewer_id"],
            "reviewer_email": r["reviewer_email"],
            "rows": 0,
            "documents": set(),
            "human_edited": 0,
        })
        b["rows"] += 1
        b["documents"].add(r["document_id"])
        if r["was_human_edited"] or r["action"] == "edit":
            b["human_edited"] += 1

    by_reviewer = sorted(
        ({
            "reviewer_id": b["reviewer_id"],
            "reviewer_email": b["reviewer_email"],
            "rows": b["rows"],
            "documents": len(b["documents"]),
            "human_edited": b["human_edited"],
        } for b in by.values()),
        key=lambda x: (-x["rows"], x["reviewer_email"] or ""))

    return {
        "rows": len(rows),
        "reviewers": len(by),
        "documents": len({r["document_id"] for r in rows}),
        "human_edited": sum(
            1 for r in rows if r["was_human_edited"] or r["action"] == "edit"),
        "by_reviewer": by_reviewer,
    }
