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

from typing import Iterable, List

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import Document, Review, Segment, User
from .reviews import latest_review_for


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
