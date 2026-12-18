"""Review actions: the core data-collection seam (ticket 05).

An annotator acts on one segment in one of four ways:

* ``accept`` — take the model's suggestion as the golden text.
* ``edit``   — supply a corrected text of their own.
* ``keep``   — keep the original text unchanged (stored as action ``reject``:
  the model's suggestion was rejected in favour of the original).
* ``flag``   — mark the segment as garbage / not-Tibetan / unsure; it is
  excluded from the golden set and carries a reason.

Every action APPENDS a new ``reviews`` row — nothing is ever updated or deleted
in place — so the full decision history survives for downstream golden-record
and reliability computation. A segment may therefore carry many reviews; the
"current" answer is the caller's most recent row.
"""
from __future__ import annotations

import difflib
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db.models import Review, Segment
from .suggestions import clean_feedback

# UI action -> stored action. "keep" (keep the original) is persisted as the
# model's ``reject`` action; the others map one-to-one.
_ACTION_ALIASES = {"keep": "reject", "keep-original": "reject", "original": "reject"}
VALID_ACTIONS = ("accept", "edit", "keep", "flag")


class ReviewError(ValueError):
    """A review submission that cannot be accepted as given."""


def compute_edit_spans(original: str, final: str) -> List[dict]:
    """The spans that differ between ``original`` and ``final``.

    Each entry records the operation and the before/after text for one changed
    run, computed with :class:`difflib.SequenceMatcher`. An unchanged pair
    yields an empty list. This is provenance for the golden record, not a patch
    format — it answers "what did the human change?".
    """
    if original == final:
        return []
    spans: List[dict] = []
    matcher = difflib.SequenceMatcher(a=original, b=final, autojunk=False)
    for op, a0, a1, b0, b1 in matcher.get_opcodes():
        if op == "equal":
            continue
        spans.append({
            "op": op,  # replace | insert | delete
            "original_start": a0,
            "original_end": a1,
            "original": original[a0:a1],
            "final": final[b0:b1],
        })
    return spans


def latest_review_for(session: Session, segment_id: int,
                      reviewer_id: int) -> Optional[Review]:
    """The caller's most recent review of a segment, or ``None``."""
    return session.execute(
        select(Review)
        .where(Review.segment_id == segment_id,
               Review.reviewer_id == reviewer_id)
        .order_by(Review.id.desc())
        .limit(1)).scalar_one_or_none()


def submit_review(session: Session, segment: Segment, reviewer_id: int,
                  action: str, final_text: Optional[str] = None,
                  flag_reason: Optional[str] = None,
                  provenance: Optional[list] = None,
                  suggestion_feedback: Optional[list] = None) -> Review:
    """Append a review row for ``action`` on ``segment`` and return it.

    ``final_text`` is required for ``edit`` and ignored otherwise (the golden
    text is derived: the suggestion for ``accept``, the original for ``keep``
    and ``flag``). Raises :class:`ReviewError` for an unknown action or a blank
    edit.

    ``provenance`` is the optional per-label breakdown the client computes for a
    segment review — one entry per changed syllable, each tagged with how the
    label came to be (``model_accepted``, ``model_overcorrected_kept``,
    ``human_fixed_missed`` or ``human_override``) and with the pipeline ``step``
    that proposed it (``abbreviation``, ``variants``, ``byt5``, ``archaic``,
    ``particles``; null for a span only the human touched). When given it is stored in the
    ``edit_spans`` JSON column verbatim, so the training export can say exactly
    which parts of a sentence were the model's and which were the human's. When
    omitted we fall back to the plain char-span diff for an edit.
    """
    if action not in VALID_ACTIONS:
        raise ReviewError("Unknown action: %r" % (action,))

    original = segment.original_text
    suggestion = segment.tispell_output if segment.tispell_output is not None else original

    was_edited = False
    flagged = False
    reason = None
    spans: Optional[List[dict]] = None

    if action == "accept":
        golden = suggestion
    elif action == "keep":
        golden = original
    elif action == "flag":
        golden = original
        flagged = True
        reason = (flag_reason or "").strip() or "unspecified"
    else:  # edit
        if final_text is None or not final_text.strip():
            raise ReviewError("An edit needs non-empty final_text.")
        golden = final_text
        was_edited = True
        spans = compute_edit_spans(original, golden)

    # A client-supplied per-label breakdown supersedes the char-span diff: it is
    # the richer record (it says WHY each label is what it is, not just where it
    # differs). We keep it even for accept/keep, since a segment's provenance can
    # mix model-accepted, kept-overcorrection and human-caught labels at once.
    if provenance:
        spans = provenance

    review = Review(
        segment_id=segment.id,
        reviewer_id=reviewer_id,
        final_text=golden,
        action=_ACTION_ALIASES.get(action, action),
        was_human_edited=was_edited,
        edit_spans=spans,
        flagged=flagged,
        flag_reason=reason,
        model_version=segment.model_version,
        suggestion_feedback=clean_feedback(suggestion_feedback),
    )
    session.add(review)
    session.flush()
    session.refresh(review)  # load the DB-defaulted created_at
    return review


def review_as_dict(review: Optional[Review]) -> Optional[dict]:
    """Serialise a review row for the API, or ``None``."""
    if review is None:
        return None
    return {
        "id": review.id,
        "segment_id": review.segment_id,
        "action": review.action,
        "final_text": review.final_text,
        "was_human_edited": review.was_human_edited,
        "edit_spans": review.edit_spans,
        "flagged": review.flagged,
        "flag_reason": review.flag_reason,
        "model_version": review.model_version,
        "suggestion_feedback": review.suggestion_feedback,
        "created_at": review.created_at.isoformat() if review.created_at else None,
    }
