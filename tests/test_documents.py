"""HTTP-seam tests for ticket 02: upload -> read-back, via TestClient.

Each test uses the disposable in-memory DB from conftest. The admin identity is
driven through the dev-login seam: an admin email on the allow-list plus the
``X-Dev-User-Email`` header.
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from tispell.auth import DEV_USER_HEADER

ADMIN = {DEV_USER_HEADER: "admin@example.com"}
ANNOTATOR = {DEV_USER_HEADER: "annotator@example.com"}


@pytest.fixture(autouse=True)
def _admin_allowlist(monkeypatch):
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "admin@example.com")


def _upload(client, name, data, title="A document", headers=ADMIN):
    return client.post(
        "/api/documents",
        files={"file": (name, data.encode("utf-8") if isinstance(data, str) else data)},
        data={"title": title},
        headers=headers,
    )


def test_admin_uploads_txt_and_reads_back_in_order(client):
    text = "ང་ནི་སློབ་མ་ཡིན།བོད་སྐད་སྦྱོང་གི་ཡོད།དགེ་རྒན་རེད།"
    up = _upload(client, "doc.txt", text)
    assert up.status_code == 201
    body = up.json()
    assert body["title"] == "A document"
    assert body["status"] == "new"
    assert body["segment_count"] == 3
    doc_id = body["id"]

    read = client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN)
    assert read.status_code == 200
    segs = read.json()["segments"]
    assert [s["index"] for s in segs] == [0, 1, 2]
    assert all(s["original_text"].endswith("།") for s in segs)
    # Ticket 03: the upload background task has pre-computed each segment's
    # suggestion/confidence/model_version by the time the read-back happens.
    assert all(s["tispell_output"] is not None for s in segs)
    assert all(s["model_version"] == "fake-0" for s in segs)
    assert all(0.0 <= s["confidence"] <= 1.0 for s in segs)
    # Exact recombination from the persisted segments.
    assert "".join(s["original_text"] for s in segs) == text
    # char_start offsets are contiguous and correct.
    offset = 0
    for s in segs:
        assert s["char_start"] == offset
        offset = s["char_end"]


def test_upload_json_array_of_strings(client):
    lines = ["ཀ།", "ཁ།", "ག།"]
    up = _upload(client, "doc.json", json.dumps(lines))
    assert up.status_code == 201
    doc_id = up.json()["id"]
    segs = client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN).json()["segments"]
    assert "".join(s["original_text"] for s in segs) == "\n".join(lines)


def test_upload_json_array_of_objects(client):
    payload = [{"id": 10, "text": "ཀ།"}, {"id": 11, "text": "ཁ།"}]
    up = _upload(client, "doc.json", json.dumps(payload))
    assert up.status_code == 201
    doc_id = up.json()["id"]
    segs = client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN).json()["segments"]
    assert [s["original_text"] for s in segs] == ["ཀ།", "\nཁ།"]


def test_overlong_span_triggers_newline_fallback(client, monkeypatch):
    monkeypatch.setenv("TISPELL_MAX_SEGMENT_CHARS", "20")
    line = "ཨ" * 10
    text = "\n".join([line, line, line])  # 32 chars, no shad
    up = _upload(client, "long.txt", text)
    assert up.status_code == 201
    assert up.json()["segment_count"] == 3
    doc_id = up.json()["id"]
    segs = client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN).json()["segments"]
    assert all(len(s["original_text"]) <= 20 for s in segs)
    assert "".join(s["original_text"] for s in segs) == text


def test_any_user_can_upload_their_own_document(client):
    # Grammarly-style: any signed-in user (not just admins) uploads their own.
    up = _upload(client, "doc.txt", "ཀ།ཁ།", headers=ANNOTATOR)
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    # The uploader can read it back.
    mine = client.get("/api/documents/%d/segments" % doc_id, headers=ANNOTATOR)
    assert mine.status_code == 200
    # But another user cannot see someone else's document (private).
    theirs = client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN)
    assert theirs.status_code == 404


def test_unsupported_file_type_is_422(client):
    up = _upload(client, "doc.pdf", "ཀ།")
    assert up.status_code == 422


def test_empty_document_is_422(client):
    up = _upload(client, "doc.txt", "")
    assert up.status_code == 422


def test_read_missing_document_is_404(client):
    assert client.get("/api/documents/999/segments", headers=ADMIN).status_code == 404


def _docx_bytes(paragraphs):
    """A minimal .docx: a zip whose word/document.xml holds the paragraphs."""
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = "".join(
        "<w:p><w:r><w:t>%s</w:t></w:r></w:p>" % p for p in paragraphs)
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<w:document %s><w:body>%s</w:body></w:document>' % (ns, body))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml.encode("utf-8"))
    return buf.getvalue()


def test_upload_docx_extracts_text_and_segments(client):
    data = _docx_bytes(["ང་ནི་སློབ་མ་ཡིན།", "བོད་སྐད་སྦྱོང་གི་ཡོད།"])
    up = _upload(client, "essay.docx", data)
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    segs = client.get(
        "/api/documents/%d/segments" % doc_id, headers=ADMIN).json()["segments"]
    text = "".join(s["original_text"] for s in segs)
    # Both paragraphs' Tibetan survived the .docx extraction.
    assert "ང་ནི་སློབ་མ་ཡིན།" in text
    assert "བོད་སྐད་སྦྱོང་གི་ཡོད།" in text


def test_upload_non_docx_zip_is_422(client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("notes.txt", "hello")  # a zip, but not a Word document
    up = _upload(client, "fake.docx", buf.getvalue())
    assert up.status_code == 422


def test_owner_deletes_a_document_with_its_reviews_and_claim(client):
    doc_id = _upload(client, "doc.txt", "ཀ།ཁ།").json()["id"]
    client.post("/api/documents/%d/claim" % doc_id, headers=ADMIN)
    seg = client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN).json()["segments"][0]
    client.post("/api/segments/%d/review" % seg["id"], json={"action": "accept"}, headers=ADMIN)

    gone = client.delete("/api/documents/%d" % doc_id, headers=ADMIN)
    assert gone.status_code == 200
    assert client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN).status_code == 404
    pool = client.get("/api/pool", headers=ADMIN).json()["documents"]
    assert doc_id not in [d["id"] for d in pool]


def test_you_cannot_delete_someone_elses_document(client):
    doc_id = _upload(client, "doc.txt", "ཀ།ཁ།").json()["id"]
    other = client.delete("/api/documents/%d" % doc_id, headers=ANNOTATOR)
    assert other.status_code == 404
    assert client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN).status_code == 200


def test_start_over_removes_reviews_and_the_claim(client):
    doc_id = _upload(client, "doc.txt", "ཀ།ཁ།").json()["id"]
    segs = client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN).json()["segments"]
    for seg in segs:
        client.post("/api/segments/%d/review" % seg["id"], json={"action": "accept"}, headers=ADMIN)
    before = client.get("/api/pool", headers=ADMIN).json()["documents"][0]
    assert before["reviewed_segments"] == 2

    assert client.post("/api/documents/%d/reset" % doc_id, headers=ADMIN).status_code == 200
    after = client.get("/api/pool", headers=ADMIN).json()["documents"][0]
    assert after["reviewed_segments"] == 0
    assert after["claimed"] is False
    assert after["status"] == "ready"
    assert client.post("/api/documents/%d/reset" % doc_id, headers=ANNOTATOR).status_code == 404


def test_undo_clears_one_sentence_review(client):
    doc_id = _upload(client, "doc.txt", "ཀ།ཁ།").json()["id"]
    segs = client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN).json()["segments"]
    client.post("/api/segments/%d/review" % segs[0]["id"], json={"action": "accept"}, headers=ADMIN)
    gone = client.delete("/api/segments/%d/review" % segs[0]["id"], headers=ADMIN)
    assert gone.status_code == 200
    again = client.get("/api/documents/%d/segments" % doc_id, headers=ADMIN).json()["segments"]
    assert again[0]["my_review"] is None
    assert client.delete("/api/segments/%d/review" % segs[0]["id"], headers=ANNOTATOR).status_code == 404


def test_duplicate_titles_get_stable_numbered_suffix(client):
    """Same-title uploads are numbered once, at creation, and never renumbered.

    "demo-book", then "demo-book (2)", then "demo-book (3)". Deleting an earlier
    one must NOT renumber the survivors; a freed-up base name is reused."""
    first = _upload(client, "a.txt", "ཀ།", title="demo-book").json()
    second = _upload(client, "b.txt", "ཁ།", title="demo-book").json()
    third = _upload(client, "c.txt", "ག", title="demo-book").json()
    assert first["title"] == "demo-book"
    assert second["title"] == "demo-book (2)"
    assert third["title"] == "demo-book (3)"

    # Delete the first; the survivors keep their numbers (no renumbering).
    assert client.delete("/api/documents/%d" % first["id"], headers=ADMIN).status_code == 200
    titles = {d["title"] for d in client.get("/api/pool", headers=ADMIN).json()["documents"]}
    assert titles == {"demo-book (2)", "demo-book (3)"}

    # A new upload reuses the now-free base name rather than inventing "(4)".
    fourth = _upload(client, "d.txt", "ང", title="demo-book").json()
    assert fourth["title"] == "demo-book"


def test_duplicate_titles_are_per_user(client):
    """Numbering is scoped to the uploader: two people can both have "demo-book"."""
    mine = _upload(client, "a.txt", "ཀ།", title="demo-book", headers=ANNOTATOR).json()
    theirs = _upload(client, "b.txt", "ཁ།", title="demo-book", headers=ADMIN).json()
    assert mine["title"] == "demo-book"
    assert theirs["title"] == "demo-book"


def test_look_alike_titles_are_still_numbered(client):
    """A title that only differs by an invisible character or spacing is the
    same name to a person, so it is numbered too, and stored cleaned."""
    titles = [_upload(client, "%d.txt" % n, "ཀ།", title=t).json()["title"]
              for n, t in enumerate(["z", "z​", " z ", "﻿z", "z‍"])]
    assert titles == ["z", "z (2)", "z (3)", "z (4)", "z (5)"]


def test_an_existing_look_alike_title_counts_as_taken(client, session_factory):
    """Titles saved before this rule (with a hidden character) still block the
    plain name, so the next plain "z" does not look like a duplicate."""
    from tispell.db.models import Document, User
    _upload(client, "a.txt", "ཀ།", title="seed")          # creates the admin user
    with session_factory() as s:
        admin = s.query(User).filter_by(email="admin@example.com").one()
        s.add(Document(title="z​", uploaded_by=admin.id, status="ready"))
        s.commit()
    assert _upload(client, "b.txt", "ཁ།", title="z").json()["title"] == "z (2)"


def test_clean_title_keeps_tibetan_and_ordinary_text():
    from tispell.ingest import clean_title
    assert clean_title("བོད་ཡིག  དཔེ་ཆ") == "བོད་ཡིག དཔེ་ཆ"
    assert clean_title("demo-book (2)") == "demo-book (2)"
    assert clean_title("​") == ""
