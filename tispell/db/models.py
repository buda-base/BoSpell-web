"""SQLAlchemy 2.0 ORM models for the TiSpell v2 schema (walking skeleton).

Design notes
------------
* Constrained string columns (``users.role``, ``documents.status``,
  ``reviews.action``) are plain ``VARCHAR`` + ``CHECK`` rather than native
  Postgres ``ENUM`` types: this keeps ``create_all`` idempotent, portable to
  SQLite for tests, and free of enum-type migration headaches. Allowed values
  live next to each model as tuples.
* ``reviews`` is **append-only**: every annotator action writes a NEW row, and
  there may be MULTIPLE review rows per segment (no unique constraint on
  ``segment_id``). The latest / consensus view is computed downstream — nothing
  is ever mutated or deleted in place.
* ``edit_spans`` is a portable ``JSON`` column (TEXT on SQLite, native JSON on
  Postgres).

This is the EMPTY v2 schema only. No DAO/query helpers and no endpoints beyond
what ``GET /api/me`` needs are defined in this ticket.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from sqlalchemy import (JSON, Boolean, CheckConstraint, DateTime, Float,
                        ForeignKey, Integer, String, Text, UniqueConstraint,
                        func)
from sqlalchemy.orm import (DeclarativeBase, Mapped, mapped_column,
                            relationship)

# ---- Allowed values for the constrained columns ---------------------------
USER_ROLES = ("admin", "annotator")
# Document lifecycle:
#   new        -> just uploaded, model pre-compute not yet run (pending)
#   processing -> pre-compute running (model filling suggestions)
#   ready      -> pre-compute done, every unreviewed segment has a suggestion
#   in_progress-> under review (a later ticket claims/reviews it)
#   done       -> fully reviewed
#   failed     -> pre-compute errored; safe to re-score
# 'processing'/'ready'/'failed' were added by the model pre-compute ticket.
DOCUMENT_STATUSES = ("new", "processing", "ready", "in_progress", "done", "failed")
# Append-only review actions. 'accept' = took the model output as-is,
# 'edit' = corrected it, 'reject' = kept the original, 'flag' = raised an issue.
REVIEW_ACTIONS = ("accept", "edit", "reject", "flag")


def _in(column: str, values) -> str:
    joined = ", ".join("'%s'" % v for v in values)
    return "%s IN (%s)" % (column, joined)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(_in("role", USER_ROLES), name="ck_users_role"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="annotator")
    # Downstream reliability signal (e.g. agreement with golden records); unset
    # until there is review history to score against.
    reliability_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return "<User id=%s email=%r role=%s>" % (self.id, self.email, self.role)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(_in("status", DOCUMENT_STATUSES), name="ck_documents_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    uploaded_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="new")
    # Why a document is ``failed`` (the error message), else NULL.
    status_detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    uploader: Mapped[Optional[User]] = relationship("User")
    segments: Mapped[List["Segment"]] = relationship(
        "Segment", back_populates="document", cascade="all, delete-orphan")

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return "<Document id=%s title=%r status=%s>" % (self.id, self.title, self.status)


class Segment(Base):
    """One reviewable unit of a document and the model's pre-computed output.

    ``tispell_output`` / ``confidence`` / ``model_version`` are nullable because
    the model pre-compute step (a later ticket) fills them after ingest.

    The segments of a document form an EXACT partition of the document's
    canonical text: concatenating every ``original_text`` in ``index`` order
    reproduces the input byte-for-byte. ``char_start`` records each segment's
    offset into that canonical text, so position is explicit and the document
    can be recombined exactly later.
    """
    __tablename__ = "segments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    # 0-based position within the document.
    index: Mapped[int] = mapped_column(Integer, nullable=False)
    # Character offset of this segment into the document's canonical text.
    char_start: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    original_text: Mapped[str] = mapped_column(Text, nullable=False)
    tispell_output: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    model_version: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # Audit trail of the review pipeline for this segment:
    #   {"byt5_input": <text byT5 saw>, "stages": [{"step", "output", "changed"}]}
    # NULL for segments scored before the pipeline existed (or with the bare model).
    stage_outputs: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # When the model result was stored. Lets the review screen ask only for
    # what changed since its last look instead of re-reading a whole book.
    scored_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    document: Mapped[Document] = relationship("Document", back_populates="segments")
    reviews: Mapped[List["Review"]] = relationship(
        "Review", back_populates="segment", cascade="all, delete-orphan")

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return "<Segment id=%s doc=%s index=%s>" % (self.id, self.document_id, self.index)


class Review(Base):
    """An append-only record of one annotator action on one segment.

    There is no unique constraint on ``segment_id``: a segment may collect many
    reviews (multiple annotators, or the same annotator revisiting). Rows are
    only ever inserted — never updated or deleted — so the full decision history
    is preserved for downstream golden-record / reliability computation.
    """
    __tablename__ = "reviews"
    __table_args__ = (
        CheckConstraint(_in("action", REVIEW_ACTIONS), name="ck_reviews_action"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    segment_id: Mapped[int] = mapped_column(
        ForeignKey("segments.id", ondelete="CASCADE"), nullable=False, index=True)
    reviewer_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    # The reviewer's authoritative text for the segment (the labeled answer).
    final_text: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    was_human_edited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Character spans the human changed, as JSON (shape defined in a later ticket).
    edit_spans: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    flagged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    flag_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The model version the reviewer was shown, for provenance.
    model_version: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # What the reviewer did with BoOrtho's one-click suggestions: a list of
    # {"key": "<step>:<record id>", "outcome": "accepted" | "typed_other"}.
    # A suggestion that was shown but is not listed was ignored.
    suggestion_feedback: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)

    segment: Mapped[Segment] = relationship("Segment", back_populates="reviews")
    reviewer: Mapped[User] = relationship("User")

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return "<Review id=%s segment=%s reviewer=%s action=%s>" % (
            self.id, self.segment_id, self.reviewer_id, self.action)


class Claim(Base):
    """A reviewer's claim over a WHOLE document (self-serve pool).

    A document is held by at most one reviewer at a time — enforced by the
    unique constraint on ``document_id`` — so there is never more than one live
    claim row per document. A claim is *released* by DELETING its row, returning
    the document to the pool; nothing is kept here (the review history lives in
    ``reviews``). ``last_active_at`` is bumped on every action by the holder; a
    claim idle past the stale threshold is auto-released (swept) so an abandoned
    document returns to the pool without an admin.
    """
    __tablename__ = "claims"
    __table_args__ = (
        UniqueConstraint("document_id", name="uq_claims_document"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Last time the holder did something on this document; drives auto-release.
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)

    document: Mapped[Document] = relationship("Document")
    user: Mapped[User] = relationship("User")

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return "<Claim id=%s doc=%s user=%s>" % (self.id, self.document_id, self.user_id)
