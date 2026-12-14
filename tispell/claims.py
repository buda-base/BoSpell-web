"""Pool & claim lifecycle for TiSpell v2 (ticket 04).

A document is claimed WHOLE: at most one reviewer holds a document at a time.
Claiming is a self-serve pool operation — a reviewer takes an available
document, works through its segments, and either RELEASES it (returning it to
the pool) or, if they go idle, has it AUTO-RELEASED for them.

Auto-release: a claim whose ``last_active_at`` is older than the stale
threshold (default 30 minutes, env ``TISPELL_STALE_CLAIM_MINUTES``) is swept —
deleted — so an abandoned document returns to the pool without admin action.
The sweep is lazy: it runs whenever the pool is read or a claim is attempted,
so no background job is required.

This module has no web / network dependency; the HTTP wiring lives in
:mod:`tispell.app` and drives these functions through the current-user seam
(so tests can act as different annotators by swapping the identity header).
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db.models import Claim, Document, Review, Segment, User

DEFAULT_STALE_CLAIM_MINUTES = 30
STALE_CLAIM_MINUTES_ENV = "TISPELL_STALE_CLAIM_MINUTES"


class ClaimConflict(Exception):
    """Raised when a document is already held by a DIFFERENT reviewer."""

    def __init__(self, holder_email: str) -> None:
        super().__init__("Document is already claimed by %s" % holder_email)
        self.holder_email = holder_email


def _utcnow() -> datetime:
    # Naive UTC throughout, so comparisons behave identically on SQLite (tests)
    # and Postgres (prod). ``claimed_at`` still gets its DB-side default.
    return datetime.utcnow()


def stale_claim_minutes() -> int:
    """Inactivity window before a claim is auto-released (minutes)."""
    raw = (os.environ.get(STALE_CLAIM_MINUTES_ENV) or "").strip()
    if not raw:
        return DEFAULT_STALE_CLAIM_MINUTES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_STALE_CLAIM_MINUTES
    return value if value > 0 else DEFAULT_STALE_CLAIM_MINUTES


def stale_cutoff(now: Optional[datetime] = None) -> datetime:
    """Claims last active before this instant are stale."""
    return (now or _utcnow()) - timedelta(minutes=stale_claim_minutes())


def release_stale_claims(session: Session, now: Optional[datetime] = None) -> int:
    """Delete every claim idle past the threshold. Returns how many were swept.

    The caller owns the transaction; this flushes so a subsequent claim on the
    freed document does not trip the one-claim-per-document constraint.
    """
    cutoff = stale_cutoff(now)
    stale = session.execute(
        select(Claim).where(Claim.last_active_at < cutoff)).scalars().all()
    for claim in stale:
        session.delete(claim)
    if stale:
        session.flush()
    return len(stale)


def claim_for_document(session: Session, document_id: int) -> Optional[Claim]:
    """The single live claim on a document, or ``None`` if it is in the pool."""
    return session.execute(
        select(Claim).where(Claim.document_id == document_id)
    ).scalar_one_or_none()


def claim_document(session: Session, document_id: int, user_id: int,
                   now: Optional[datetime] = None) -> Claim:
    """Claim a whole document for ``user_id``.

    Stale claims are swept first. If the document is held by someone else,
    :class:`ClaimConflict` is raised. If the caller already holds it, the claim
    is refreshed (``last_active_at`` bumped) and returned — claiming is
    idempotent for the holder. The caller must ensure the document exists.
    """
    release_stale_claims(session, now=now)
    existing = claim_for_document(session, document_id)
    if existing is not None:
        if existing.user_id != user_id:
            holder = session.get(User, existing.user_id)
            raise ClaimConflict(holder.email if holder else "another reviewer")
        existing.last_active_at = now or _utcnow()
        session.flush()
        return existing
    claim = Claim(document_id=document_id, user_id=user_id,
                  last_active_at=now or _utcnow())
    session.add(claim)
    session.flush()
    session.refresh(claim)  # load the DB-defaulted claimed_at for the response
    return claim


def release_document(session: Session, document_id: int, user_id: int) -> None:
    """Release a document the caller holds, returning it to the pool.

    Raises :class:`LookupError` if the document is not currently claimed, and
    :class:`PermissionError` if it is held by a different reviewer.
    """
    claim = claim_for_document(session, document_id)
    if claim is None:
        raise LookupError("Document is not claimed")
    if claim.user_id != user_id:
        raise PermissionError("Not the holder of this claim")
    session.delete(claim)
    session.flush()


def _total_segments(session: Session) -> Dict[int, int]:
    rows = session.execute(
        select(Segment.document_id, func.count(Segment.id))
        .group_by(Segment.document_id)).all()
    return {doc_id: count for doc_id, count in rows}


def _reviewed_segments(session: Session) -> Dict[int, int]:
    """Per document: how many distinct segments have at least one review."""
    rows = session.execute(
        select(Segment.document_id,
               func.count(func.distinct(Review.segment_id)))
        .join(Review, Review.segment_id == Segment.id)
        .group_by(Segment.document_id)).all()
    return {doc_id: count for doc_id, count in rows}


def pool(session: Session, user_id: int,
         now: Optional[datetime] = None) -> List[dict]:
    """The self-serve pool as the given reviewer sees it.

    Sweeps stale claims first, then returns every document with its claim state
    and progress (segments reviewed / total), flagging the ones the caller
    holds so the home screen can offer "resume" vs "claim".
    """
    release_stale_claims(session, now=now)
    documents = session.execute(
        select(Document)
        .where(Document.uploaded_by == user_id)
        .order_by(Document.id)).scalars().all()
    totals = _total_segments(session)
    reviewed = _reviewed_segments(session)
    claims = {c.document_id: c
              for c in session.execute(select(Claim)).scalars().all()}

    out: List[dict] = []
    for doc in documents:
        claim = claims.get(doc.id)
        holder = session.get(User, claim.user_id) if claim is not None else None
        out.append({
            "id": doc.id,
            "title": doc.title,
            "status": doc.status,
            "total_segments": totals.get(doc.id, 0),
            "reviewed_segments": reviewed.get(doc.id, 0),
            "available": claim is None,
            "claimed": claim is not None,
            "claimed_by_me": claim is not None and claim.user_id == user_id,
            "claimed_by": holder.email if holder is not None else None,
            "claimed_at": claim.claimed_at.isoformat() if claim else None,
        })
    return out
