"""The empty v2 schema: tables exist and the append-only review design holds."""
from __future__ import annotations

from sqlalchemy import inspect

from tispell.db.models import Claim, Document, Review, Segment, User


def test_all_v2_tables_created(engine):
    names = set(inspect(engine).get_table_names())
    assert {"users", "documents", "segments", "reviews", "claims"} <= names


def test_segment_and_multiple_reviews_round_trip(session_factory):
    session = session_factory()
    try:
        user = User(email="rev@example.com", role="annotator")
        session.add(user)
        session.flush()

        doc = Document(title="A doc", uploaded_by=user.id, status="new")
        session.add(doc)
        session.flush()

        seg = Segment(document_id=doc.id, index=0, original_text="original",
                      tispell_output="model out", confidence=0.5,
                      model_version="fake-0")
        session.add(seg)
        session.flush()

        # Append-only: two reviews for the SAME segment are allowed.
        session.add(Review(segment_id=seg.id, reviewer_id=user.id,
                            final_text="first", action="edit",
                            was_human_edited=True, edit_spans=[[0, 3]],
                            flagged=False, model_version="fake-0"))
        session.add(Review(segment_id=seg.id, reviewer_id=user.id,
                            final_text="second", action="accept",
                            was_human_edited=False, flagged=False,
                            model_version="fake-0"))
        session.commit()

        reviews = session.query(Review).filter_by(segment_id=seg.id).all()
        assert len(reviews) == 2
        edited = next(r for r in reviews if r.action == "edit")
        assert edited.edit_spans == [[0, 3]]
    finally:
        session.close()


def test_claim_round_trip(session_factory):
    session = session_factory()
    try:
        user = User(email="claimer@example.com", role="annotator")
        session.add(user)
        session.flush()
        doc = Document(title="Claimable", status="new")
        session.add(doc)
        session.flush()
        session.add(Claim(document_id=doc.id, user_id=user.id))
        session.commit()
        assert session.query(Claim).count() == 1
    finally:
        session.close()
