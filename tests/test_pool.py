"""HTTP-seam tests for the pool & claim lifecycle, via TestClient.

The product is private/Grammarly-style: any signed-in user uploads their own
documents and sees only their own. Different users are simulated through the
current-user seam (the ``X-Dev-User-Email`` header). "Claiming" is the
lightweight "I'm working on this one" marker the home screen uses; a user can
only claim/release/see their own documents. Elapsed time (for auto-release) is
simulated by back-dating a claim's ``last_active_at`` directly in the DB.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from tispell.auth import DEV_USER_HEADER
from tispell.claims import stale_claim_minutes
from tispell.db.models import Claim, Review, Segment, User

ALICE = {DEV_USER_HEADER: "alice@example.com"}
BOB = {DEV_USER_HEADER: "bob@example.com"}


def _upload(client, text="ཀ།ཁ།ག།", title="A document", headers=ALICE):
    """Any signed-in user can upload a document of their own."""
    resp = client.post(
        "/api/documents",
        files={"file": ("doc.txt", text.encode("utf-8"))},
        data={"title": title},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _pool_entry(client, doc_id, headers):
    body = client.get("/api/pool", headers=headers).json()
    return next((d for d in body["documents"] if d["id"] == doc_id), None)


# --------------------------------------------------------------------------
# Pool visibility (private: you see only your own documents)
# --------------------------------------------------------------------------
def test_pool_lists_my_documents_with_progress(client):
    doc_id = _upload(client, text="ཀ།ཁ།ག།")  # 3 segments
    entry = _pool_entry(client, doc_id, ALICE)
    assert entry is not None
    assert entry["total_segments"] == 3
    assert entry["reviewed_segments"] == 0
    assert entry["available"] is True
    assert entry["claimed"] is False
    assert entry["claimed_by_me"] is False


def test_pool_is_private_to_each_user(client):
    doc_id = _upload(client, headers=ALICE)
    # Bob never sees Alice's document in his pool.
    assert _pool_entry(client, doc_id, BOB) is None


def test_pool_reports_reviewed_progress(client, session_factory):
    doc_id = _upload(client, text="ཀ།ཁ།ག།")
    client.get("/api/me", headers=ALICE)
    with session_factory() as s:
        alice_id = s.execute(
            select(User).where(User.email == "alice@example.com")).scalar_one().id
        seg = s.execute(
            select(Segment).where(Segment.document_id == doc_id)
            .order_by(Segment.index)).scalars().first()
        s.add(Review(segment_id=seg.id, reviewer_id=alice_id,
                     final_text=seg.original_text, action="accept"))
        s.commit()
    entry = _pool_entry(client, doc_id, ALICE)
    assert entry["total_segments"] == 3
    assert entry["reviewed_segments"] == 1


# --------------------------------------------------------------------------
# Claim / release of your own document
# --------------------------------------------------------------------------
def test_claim_marks_document_held_by_me(client):
    doc_id = _upload(client)
    resp = client.post("/api/documents/%d/claim" % doc_id, headers=ALICE)
    assert resp.status_code == 200, resp.text
    assert resp.json()["claimed_by_me"] is True

    mine = _pool_entry(client, doc_id, ALICE)
    assert mine["claimed"] is True
    assert mine["claimed_by_me"] is True
    assert mine["available"] is False
    assert mine["claimed_by"] == "alice@example.com"


def test_reclaim_by_holder_is_idempotent(client):
    doc_id = _upload(client)
    first = client.post("/api/documents/%d/claim" % doc_id, headers=ALICE)
    again = client.post("/api/documents/%d/claim" % doc_id, headers=ALICE)
    assert first.status_code == 200
    assert again.status_code == 200
    assert again.json()["claimed_by_me"] is True


def test_cannot_claim_another_users_document(client):
    doc_id = _upload(client, headers=ALICE)
    # Bob can't claim (or even address) a document that isn't his.
    assert client.post("/api/documents/%d/claim" % doc_id, headers=BOB).status_code == 404


def test_claim_missing_document_is_404(client):
    assert client.post("/api/documents/999/claim", headers=ALICE).status_code == 404


def test_holder_can_release_their_document(client):
    doc_id = _upload(client)
    client.post("/api/documents/%d/claim" % doc_id, headers=ALICE)

    released = client.post("/api/documents/%d/release" % doc_id, headers=ALICE)
    assert released.status_code == 200
    assert released.json()["released"] is True

    back = _pool_entry(client, doc_id, ALICE)
    assert back["available"] is True
    assert back["claimed"] is False


def test_cannot_release_another_users_document(client):
    doc_id = _upload(client, headers=ALICE)
    client.post("/api/documents/%d/claim" % doc_id, headers=ALICE)
    # Bob can't release Alice's document (he can't see it at all).
    resp = client.post("/api/documents/%d/release" % doc_id, headers=BOB)
    assert resp.status_code == 404
    assert _pool_entry(client, doc_id, ALICE)["claimed_by_me"] is True


def test_release_unclaimed_document_is_404(client):
    doc_id = _upload(client)
    resp = client.post("/api/documents/%d/release" % doc_id, headers=ALICE)
    assert resp.status_code == 404


def test_release_missing_document_is_404(client):
    assert client.post("/api/documents/999/release", headers=ALICE).status_code == 404


# --------------------------------------------------------------------------
# Auto-release after inactivity
# --------------------------------------------------------------------------
def _backdate_claim(session_factory, doc_id, minutes):
    with session_factory() as s:
        claim = s.execute(
            select(Claim).where(Claim.document_id == doc_id)).scalar_one()
        claim.last_active_at = datetime.utcnow() - timedelta(minutes=minutes)
        s.commit()


def test_stale_claim_is_auto_released_and_reclaimable(client, session_factory):
    doc_id = _upload(client)
    client.post("/api/documents/%d/claim" % doc_id, headers=ALICE)

    # Simulate going idle past the 30-minute window.
    _backdate_claim(session_factory, doc_id, stale_claim_minutes() + 1)

    # Reading the pool sweeps the stale claim, so it shows available again.
    entry = _pool_entry(client, doc_id, ALICE)
    assert entry["available"] is True
    assert entry["claimed"] is False

    # And it can be re-claimed; exactly one live claim row survives.
    taken = client.post("/api/documents/%d/claim" % doc_id, headers=ALICE)
    assert taken.status_code == 200
    with session_factory() as s:
        rows = s.execute(
            select(Claim).where(Claim.document_id == doc_id)).scalars().all()
        assert len(rows) == 1


def test_claim_active_within_window_is_not_released(client, session_factory):
    doc_id = _upload(client)
    client.post("/api/documents/%d/claim" % doc_id, headers=ALICE)
    # Idle, but still inside the window.
    _backdate_claim(session_factory, doc_id, stale_claim_minutes() - 1)

    entry = _pool_entry(client, doc_id, ALICE)
    assert entry["claimed_by_me"] is True
    assert entry["available"] is False
