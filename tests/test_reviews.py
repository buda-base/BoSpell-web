"""HTTP-seam tests for ticket 05: review a segment (the core data collection).

Each test uses the disposable in-memory DB from conftest. The acting annotator
is selected through the current-user seam (``X-Dev-User-Email``). The fake
corrector collapses internal whitespace, so a segment with a double space gets a
suggestion that differs from its original — enough to tell ``accept`` (take the
suggestion) apart from ``keep`` (keep the original).
"""
from __future__ import annotations

from sqlalchemy import func, select

from tispell.auth import DEV_USER_HEADER
from tispell.db.models import Review

ALICE = {DEV_USER_HEADER: "alice@example.com"}
BOB = {DEV_USER_HEADER: "bob@example.com"}

# Segment 0 ("ཀ  ཁ།") has a double space, so its suggestion ("ཀ ཁ།") differs
# from the original; segment 1 is clean.
TEXT = "ཀ  ཁ།གཾ་ཁ།"


def _setup(client, headers=ALICE, text=TEXT):
    up = client.post(
        "/api/documents",
        files={"file": ("doc.txt", text.encode("utf-8"))},
        data={"title": "A document"},
        headers=headers,
    )
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    segs = client.get(
        "/api/documents/%d/segments" % doc_id, headers=headers).json()["segments"]
    return doc_id, segs


def _review(client, segment_id, body, headers=ALICE):
    return client.post(
        "/api/segments/%d/review" % segment_id, json=body, headers=headers)


def _review_rows(session_factory, segment_id):
    with session_factory() as s:
        return s.execute(
            select(Review).where(Review.segment_id == segment_id)
            .order_by(Review.id)).scalars().all()


# --------------------------------------------------------------------------
# The four actions
# --------------------------------------------------------------------------
def test_accept_records_the_suggestion_as_golden(client):
    _doc, segs = _setup(client)
    seg = segs[0]
    assert seg["tispell_output"] != seg["original_text"]  # a real suggestion

    resp = _review(client, seg["id"], {"action": "accept"})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["action"] == "accept"
    assert body["final_text"] == seg["tispell_output"]
    assert body["was_human_edited"] is False
    assert body["flagged"] is False
    assert body["model_version"] == "fake-0"


def test_keep_original_yields_original_text(client):
    _doc, segs = _setup(client)
    seg = segs[0]

    resp = _review(client, seg["id"], {"action": "keep"})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    # "keep the original" is persisted as the model's reject action.
    assert body["action"] == "reject"
    assert body["final_text"] == seg["original_text"]
    assert body["was_human_edited"] is False


def test_edit_records_human_text_and_edit_spans(client):
    _doc, segs = _setup(client)
    seg = segs[0]
    mine = "ཀ་ཁ།"

    resp = _review(client, seg["id"], {"action": "edit", "final_text": mine})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["action"] == "edit"
    assert body["final_text"] == mine
    assert body["was_human_edited"] is True
    assert body["model_version"] == "fake-0"
    # edit_spans captures which span changed, and how.
    assert isinstance(body["edit_spans"], list) and len(body["edit_spans"]) >= 1
    assert "op" in body["edit_spans"][0]


def test_edit_requires_nonempty_final_text(client):
    _doc, segs = _setup(client)
    seg = segs[0]
    assert _review(client, seg["id"], {"action": "edit"}).status_code == 422
    assert _review(client, seg["id"],
                   {"action": "edit", "final_text": "   "}).status_code == 422


def test_flag_marks_excluded_and_records_reason(client):
    _doc, segs = _setup(client)
    seg = segs[0]

    resp = _review(client, seg["id"],
                   {"action": "flag", "flag_reason": "not-tibetan"})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["action"] == "flag"
    assert body["flagged"] is True
    assert body["flag_reason"] == "not-tibetan"
    assert body["final_text"] == seg["original_text"]


def test_unknown_action_is_422(client):
    _doc, segs = _setup(client)
    assert _review(client, segs[0]["id"], {"action": "skip"}).status_code == 422
    assert _review(client, segs[0]["id"], {}).status_code == 422


# --------------------------------------------------------------------------
# Append-only / revisit
# --------------------------------------------------------------------------
def test_reviews_are_append_only_and_latest_wins(client, session_factory):
    _doc, segs = _setup(client)
    seg = segs[0]

    assert _review(client, seg["id"], {"action": "accept"}).status_code == 201
    assert _review(client, seg["id"], {"action": "keep"}).status_code == 201

    # Two rows survive — nothing was overwritten.
    rows = _review_rows(session_factory, seg["id"])
    assert len(rows) == 2
    assert [r.action for r in rows] == ["accept", "reject"]

    # Reading the segment back returns the caller's LATEST review.
    segs2 = client.get(
        "/api/documents/%d/segments" % _doc, headers=ALICE).json()["segments"]
    mine = next(s for s in segs2 if s["id"] == seg["id"])["my_review"]
    assert mine is not None
    assert mine["action"] == "reject"


def test_segment_without_review_has_null_my_review(client):
    _doc, segs = _setup(client)
    assert segs[0]["my_review"] is None


# --------------------------------------------------------------------------
# Ownership / 404s
# --------------------------------------------------------------------------
def test_non_owner_cannot_review(client):
    _doc, segs = _setup(client, headers=ALICE)
    # Bob can't review a segment of Alice's private document.
    resp = _review(client, segs[0]["id"], {"action": "accept"}, headers=BOB)
    assert resp.status_code == 404


def test_review_missing_segment_is_404(client):
    assert _review(client, 999, {"action": "accept"}).status_code == 404
