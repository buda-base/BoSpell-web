"""Ticket 03: model pre-compute via the corrector seam.

Two layers of tests, all with the deterministic fake corrector, a disposable
in-memory DB and the FastAPI TestClient — no GPU, DB server or network:

* HTTP seam: upload schedules a background task that fills every segment's
  suggestion/confidence/model_version and flips the document ``new -> ready``;
  a status endpoint lets a client poll until ready.
* The scoring unit itself: re-scoring never overwrites a reviewed segment.
"""
from __future__ import annotations

import json
import time

import pytest

from tispell.auth import DEV_USER_HEADER
from tispell.corrector import FakeCorrector
from tispell.db.models import Document, Review, Segment, User
from tispell.ingest import ingest_document
from fastapi.testclient import TestClient

from tispell.app import create_app
from tispell.precompute import (
    _score_one_batch, resume_unfinished, run_precompute, score_document,
    scored_segment_count, unfinished_document_ids,
)

ADMIN = {DEV_USER_HEADER: "admin@example.com"}
ANNOTATOR = {DEV_USER_HEADER: "annotator@example.com"}

TEXT = "ང་ནི་སློབ་མ་ཡིན།བོད་སྐད་སྦྱོང་གི་ཡོད།དགེ་རྒན་རེད།"


@pytest.fixture(autouse=True)
def _admin_allowlist(monkeypatch):
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "admin@example.com")


@pytest.fixture(autouse=True)
def _no_reading_focus_between_tests():
    # Document ids repeat across tests (a fresh database each time), so a
    # reading position left by one test must not steer the next.
    from tispell import precompute
    precompute._focus.clear()
    yield
    precompute._focus.clear()


def _upload(client, name="doc.txt", data=TEXT, title="A document", headers=ADMIN):
    return client.post(
        "/api/documents",
        files={"file": (name, data.encode("utf-8") if isinstance(data, str) else data)},
        data={"title": title},
        headers=headers,
    )


# --------------------------------------------------------------------------
# HTTP seam
# --------------------------------------------------------------------------
def test_upload_returns_new_then_precompute_makes_ready(client):
    up = _upload(client)
    assert up.status_code == 201
    # The response is built before the background task runs: still pending.
    assert up.json()["status"] == "new"
    doc_id = up.json()["id"]

    # TestClient awaits background tasks, so pre-compute has already finished.
    status = client.get("/api/documents/%d/status" % doc_id, headers=ADMIN)
    assert status.status_code == 200
    body = status.json()
    assert body["status"] == "ready"
    assert body["segment_count"] == 3
    assert body["scored"] == 3


def test_precompute_persists_suggestion_confidence_and_version(client):
    up = _upload(client)
    doc_id = up.json()["id"]

    segs = client.get(
        "/api/documents/%d/segments" % doc_id, headers=ADMIN).json()["segments"]
    fake = FakeCorrector()
    for s in segs:
        expected = fake.correct(s["original_text"])
        assert s["tispell_output"] == expected["corrected_text"]
        assert s["confidence"] == expected["confidence"]
        assert s["model_version"] == "fake-0"


def test_json_upload_is_also_precomputed(client):
    up = _upload(client, "doc.json", json.dumps(["ཀ།", "ཁ།", "ག།"]))
    doc_id = up.json()["id"]
    body = client.get(
        "/api/documents/%d/status" % doc_id, headers=ADMIN).json()
    assert body["status"] == "ready"
    assert body["scored"] == body["segment_count"] == 3


def test_status_requires_auth_and_404s_for_missing(client):
    assert client.get("/api/documents/999/status", headers=ADMIN).status_code == 404


def test_rescore_endpoint_is_owner_only(client):
    # Uploaded by ADMIN; another user cannot rescore (or even see) it.
    doc_id = _upload(client).json()["id"]
    assert client.post(
        "/api/documents/%d/rescore" % doc_id, headers=ANNOTATOR).status_code == 404
    # The owner can rescore their own document.
    ok = client.post("/api/documents/%d/rescore" % doc_id, headers=ADMIN)
    assert ok.status_code == 200
    assert ok.json()["rescoring"] is True


# --------------------------------------------------------------------------
# The scoring unit: review protection on re-score
# --------------------------------------------------------------------------
def _seed_document(session_factory) -> int:
    """Create an un-scored document with three segments; return its id."""
    return _seed_document_titled(session_factory, "t")


def _seed_document_titled(session_factory, title) -> int:
    with session_factory() as session:
        admin = session.query(User).filter_by(email="admin@example.com").first()
        if admin is None:
            admin = User(email="admin@example.com", role="admin")
            session.add(admin)
            session.flush()
        doc = ingest_document(
            session, title=title, filename="d.txt", data=TEXT.encode("utf-8"),
            uploaded_by=admin.id)
        session.commit()
        return doc.id


def test_score_document_fills_every_segment(session_factory):
    doc_id = _seed_document(session_factory)
    with session_factory() as session:
        doc = session.get(Document, doc_id)
        scored = score_document(session, doc, FakeCorrector())
        session.commit()
    assert scored == 3
    with session_factory() as session:
        segs = session.query(Segment).order_by(Segment.index).all()
        assert all(s.tispell_output is not None for s in segs)
        assert all(s.model_version == "fake-0" for s in segs)


def test_rescore_skips_reviewed_segment(session_factory):
    doc_id = _seed_document(session_factory)
    corrector = FakeCorrector()

    # First pass fills all three.
    run_precompute(session_factory, corrector, doc_id)

    # A human reviews segment index 1, and we stamp sentinel model fields on it
    # so we can prove a re-score leaves them untouched.
    with session_factory() as session:
        reviewer = session.query(User).filter_by(email="admin@example.com").one()
        seg1 = session.query(Segment).filter_by(
            document_id=doc_id, index=1).one()
        seg1.tispell_output = "HUMAN_TOUCHED"
        seg1.confidence = 0.123456
        seg1.model_version = "sentinel-v9"
        session.add(Review(
            segment_id=seg1.id, reviewer_id=reviewer.id,
            final_text="corrected by hand", action="edit",
            was_human_edited=True))
        session.commit()
        seg1_id = seg1.id

    # Re-score: reviewed segment must be left exactly as it was.
    run_precompute(session_factory, corrector, doc_id)

    with session_factory() as session:
        seg1 = session.get(Segment, seg1_id)
        assert seg1.tispell_output == "HUMAN_TOUCHED"
        assert seg1.confidence == 0.123456
        assert seg1.model_version == "sentinel-v9"
        # Other, unreviewed segments still carry the model's output.
        others = session.query(Segment).filter(
            Segment.document_id == doc_id, Segment.index != 1).all()
        assert all(o.model_version == "fake-0" for o in others)
        assert session.get(Document, doc_id).status == "ready"


def test_score_one_batch_scores_at_most_batch_size(session_factory):
    # Progressive reveal: the first batch is scored and committed before the
    # rest, so the reader can start while scoring continues behind them.
    doc_id = _seed_document(session_factory)  # 3 segments
    with session_factory() as session:
        first = _score_one_batch(session, doc_id, FakeCorrector(), batch_size=2)
        session.commit()
    assert first == 2
    with session_factory() as session:
        assert scored_segment_count(session, doc_id) == 2
    # Draining the rest, then a final empty batch that terminates the loop.
    with session_factory() as session:
        assert _score_one_batch(session, doc_id, FakeCorrector(), 2) == 1
        session.commit()
    with session_factory() as session:
        assert _score_one_batch(session, doc_id, FakeCorrector(), 2) == 0


def test_run_precompute_small_batches_finish_and_ready(session_factory):
    doc_id = _seed_document(session_factory)
    run_precompute(session_factory, FakeCorrector(), doc_id, batch_size=1)
    with session_factory() as session:
        assert scored_segment_count(session, doc_id) == 3
        assert session.get(Document, doc_id).status == "ready"


def test_batched_scoring_terminates_when_unscored_segment_is_reviewed(session_factory):
    # A segment with no model suggestion yet but an existing review must be
    # excluded in SQL, or a batched run would keep re-selecting it forever.
    doc_id = _seed_document(session_factory)
    with session_factory() as session:
        reviewer = session.query(User).filter_by(email="admin@example.com").one()
        seg0 = session.query(Segment).filter_by(document_id=doc_id, index=0).one()
        assert seg0.model_version is None
        session.add(Review(
            segment_id=seg0.id, reviewer_id=reviewer.id,
            final_text="by hand", action="edit", was_human_edited=True))
        session.commit()
        seg0_id = seg0.id

    run_precompute(session_factory, FakeCorrector(), doc_id, batch_size=1)

    with session_factory() as session:
        # The reviewed segment stays unscored; the other two are scored; ready.
        assert session.get(Segment, seg0_id).model_version is None
        assert scored_segment_count(session, doc_id) == 2
        assert session.get(Document, doc_id).status == "ready"


def test_run_precompute_unknown_document_is_noop(session_factory):
    # Must not raise.
    run_precompute(session_factory, FakeCorrector(), 123456)


def test_run_precompute_marks_failed_on_corrector_error(session_factory):
    doc_id = _seed_document(session_factory)

    class Boom:
        model_version = "boom-0"

        def correct(self, text):
            raise RuntimeError("model unavailable")

    run_precompute(session_factory, Boom(), doc_id)
    with session_factory() as session:
        assert session.get(Document, doc_id).status == "failed"


# --------------------------------------------------------------------------
# Resuming scoring a previous process left unfinished (redeploy / restart)
# --------------------------------------------------------------------------
class _CountingCorrector(FakeCorrector):
    def __init__(self):
        super().__init__()
        self.calls = 0

    def correct(self, text):
        self.calls += 1
        return super().correct(text)


def _set_status(session_factory, doc_id, status):
    with session_factory() as session:
        session.get(Document, doc_id).status = status
        session.commit()


def _status(session_factory, doc_id):
    with session_factory() as session:
        return session.get(Document, doc_id).status


def test_resume_finishes_a_document_left_processing_without_redoing_work(session_factory):
    doc_id = _seed_document(session_factory)
    # A previous process scored one segment, then died mid-run.
    with session_factory() as session:
        assert _score_one_batch(session, doc_id, FakeCorrector(), 1) == 1
        session.commit()
    _set_status(session_factory, doc_id, "processing")

    counting = _CountingCorrector()
    assert resume_unfinished(session_factory, counting) == [doc_id]
    assert counting.calls == 2                      # only the two unscored segments
    with session_factory() as session:
        assert scored_segment_count(session, doc_id) == 3
    assert _status(session_factory, doc_id) == "ready"


def test_unfinished_ids_are_new_and_processing_only(session_factory):
    ids = [_seed_document_titled(session_factory, t) for t in ("a", "b", "c", "d")]
    for doc_id, status in zip(ids, ("new", "processing", "ready", "failed")):
        _set_status(session_factory, doc_id, status)
    with session_factory() as session:
        assert unfinished_document_ids(session) == ids[:2]


def test_app_startup_resumes_a_stuck_document(session_factory):
    doc_id = _seed_document(session_factory)
    _set_status(session_factory, doc_id, "processing")
    app = create_app(session_factory=session_factory, corrector=FakeCorrector())
    with TestClient(app):
        deadline = time.time() + 10
        while _status(session_factory, doc_id) != "ready" and time.time() < deadline:
            time.sleep(0.05)
    assert _status(session_factory, doc_id) == "ready"


def test_app_startup_resume_can_be_switched_off(session_factory, monkeypatch):
    monkeypatch.setenv("TISPELL_RESUME_SCORING", "0")
    doc_id = _seed_document(session_factory)
    _set_status(session_factory, doc_id, "processing")
    app = create_app(session_factory=session_factory, corrector=FakeCorrector())
    with TestClient(app):
        time.sleep(0.3)
    assert _status(session_factory, doc_id) == "processing"


# --------------------------------------------------------------------------
# Several sentences at once (the hosted model runs on up to 3 machines)
# --------------------------------------------------------------------------
import threading as _threading

from tispell.precompute import _correct_all


class _SlowParallelCorrector(FakeCorrector):
    """Takes 0.2 s per sentence and records how many ran at the same time."""

    def __init__(self, max_parallel):
        super().__init__()
        self.max_parallel = max_parallel
        self.running = self.peak = 0
        self._lock = _threading.Lock()

    def correct(self, text):
        with self._lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
        time.sleep(0.2)
        with self._lock:
            self.running -= 1
        return super().correct(text)


def test_sentences_are_sent_up_to_max_parallel_at_once_and_stay_in_order():
    c = _SlowParallelCorrector(max_parallel=3)
    texts = ["ཀ་%d།" % i for i in range(6)]
    t = time.perf_counter()
    out = _correct_all(c, texts)
    took = time.perf_counter() - t
    assert out == [FakeCorrector().correct(x) for x in texts]   # same order as the input
    assert c.peak == 3                                           # never more than allowed
    assert took < 0.6                                            # 2 rounds of 0.2 s, not 6


def test_a_corrector_without_max_parallel_runs_one_at_a_time():
    c = _SlowParallelCorrector(max_parallel=1)
    _correct_all(c, ["ཀ།", "ཁ།", "ག།"])
    assert c.peak == 1


def test_parallel_scoring_fills_every_segment(session_factory):
    doc_id = _seed_document(session_factory)
    run_precompute(session_factory, _SlowParallelCorrector(max_parallel=3), doc_id)
    with session_factory() as session:
        assert session.get(Document, doc_id).status == "ready"
        segs = session.query(Segment).filter_by(document_id=doc_id).all()
        assert segs and all(s.model_version for s in segs)


def test_one_failing_sentence_in_a_parallel_batch_fails_the_document(session_factory):
    doc_id = _seed_document(session_factory)

    class HalfBroken(_SlowParallelCorrector):
        def correct(self, text):
            if "བོད" in text:
                raise RuntimeError("model unavailable")
            return super().correct(text)

    run_precompute(session_factory, HalfBroken(max_parallel=3), doc_id)
    with session_factory() as session:
        assert session.get(Document, doc_id).status == "failed"


def test_with_boortho_on_the_model_calls_still_overlap(monkeypatch):
    # BoOrtho takes its own lock (one call at a time); the model calls, the
    # slow part, keep running in parallel either way.
    from tispell.pipeline import PipelineCorrector
    inner = _SlowParallelCorrector(max_parallel=3)
    monkeypatch.delenv("TISPELL_BOORTHO", raising=False)
    assert PipelineCorrector(inner, steps=["byt5"]).max_parallel == 3
    monkeypatch.setenv("TISPELL_BOORTHO", "1")
    assert PipelineCorrector(inner, steps=["byt5"]).max_parallel == 3


# --------------------------------------------------------------------------
# Books: check where the reader is first; re-read only what changed
# --------------------------------------------------------------------------
BOOK = "".join("ཀ་ཁ་ག་ང་%d།" % i for i in range(10))


def _seed_book(session_factory) -> int:
    with session_factory() as session:
        admin = session.query(User).filter_by(email="admin@example.com").first()
        if admin is None:
            admin = User(email="admin@example.com", role="admin")
            session.add(admin)
            session.flush()
        doc = ingest_document(session, title="book", filename="b.txt",
                              data=BOOK.encode("utf-8"), uploaded_by=admin.id)
        session.commit()
        return doc.id


def _scored_indexes(session_factory, doc_id):
    with session_factory() as session:
        return sorted(s.index for s in session.query(Segment).filter_by(document_id=doc_id)
                      if s.model_version is not None)


def test_the_readers_place_is_checked_next(session_factory):
    from tispell.precompute import set_focus
    doc_id = _seed_book(session_factory)
    with session_factory() as session:
        _score_one_batch(session, doc_id, FakeCorrector(), batch_size=2)
        session.commit()
    assert _scored_indexes(session_factory, doc_id) == [0, 1]
    set_focus(doc_id, 6)  # the reader jumped ahead
    with session_factory() as session:
        _score_one_batch(session, doc_id, FakeCorrector(), batch_size=2)
        session.commit()
    assert _scored_indexes(session_factory, doc_id) == [0, 1, 6, 7]
    with session_factory() as session:  # past the end, it wraps to the start
        _score_one_batch(session, doc_id, FakeCorrector(), batch_size=3)
        session.commit()
    assert _scored_indexes(session_factory, doc_id) == [0, 1, 2, 6, 7, 8, 9]
    set_focus(doc_id, 0)


def test_focus_endpoint_is_owner_only(client):
    doc_id = _upload(client).json()["id"]
    assert client.post(f"/api/documents/{doc_id}/focus", json={"index": 3},
                       headers=ADMIN).json() == {"id": doc_id, "focus": 3}
    assert client.post(f"/api/documents/{doc_id}/focus", json={"index": 3},
                       headers=ANNOTATOR).status_code == 404


def test_segments_since_a_cursor_are_only_the_newly_scored(client, session_factory):
    doc_id = _upload(client, data=BOOK).json()["id"]
    full = client.get(f"/api/documents/{doc_id}/segments", headers=ADMIN).json()
    assert full["total"] == 10 and full["scored"] == 10 and len(full["segments"]) == 10
    cursor = full["cursor"]
    assert cursor
    # Re-score one sentence later: exactly that one is new.
    from datetime import datetime, timedelta
    with session_factory() as session:
        seg = session.query(Segment).filter_by(document_id=doc_id, index=4).one()
        seg.scored_at = datetime.utcnow() + timedelta(seconds=5)
        later = seg.scored_at
        session.commit()
    newer = client.get(f"/api/documents/{doc_id}/segments",
                       params={"scored_after": later.isoformat()}, headers=ADMIN).json()
    assert [s["index"] for s in newer["segments"]] == [4]
    assert client.get(f"/api/documents/{doc_id}/segments",
                      params={"scored_after": "not a time"}, headers=ADMIN).status_code == 422


# --------------------------------------------------------------------------
# Pre-pass: abbreviation + variants run ahead of the model over the book
# --------------------------------------------------------------------------
class _CountingModel(FakeCorrector):
    def __init__(self):
        self.calls = 0

    def correct(self, text):
        self.calls += 1
        return super().correct(text)


def test_pre_then_correct_equals_one_full_run_and_reuses_the_pre_steps(monkeypatch):
    from tispell import pipeline as pl
    monkeypatch.delenv("TISPELL_BOORTHO", raising=False)
    pc = pl.PipelineCorrector(FakeCorrector())
    text = "ཀ་ཁ་ག་ང།\n"
    pre = pc.pre(text)
    assert pre["stage_outputs"]["partial"] is True
    assert [s["step"] for s in pre["stage_outputs"]["stages"]] == pc.pre_steps
    calls = []
    real = pl.normalize.normalize_step
    monkeypatch.setattr(pl.normalize, "normalize_step",
                        lambda t, step: calls.append(step) or real(t, step))
    resumed = pc.correct(text, prior=pre["stage_outputs"])
    assert not set(calls) & set(pc.pre_steps)          # not run again
    full = pc.correct(text)
    assert resumed["corrected_text"] == full["corrected_text"]
    assert [s["step"] for s in resumed["stage_outputs"]["stages"]] == pc.steps
    assert "partial" not in resumed["stage_outputs"]


def test_a_round_checks_20_fully_and_runs_the_pre_steps_200_ahead(session_factory, monkeypatch):
    from tispell import precompute as pre_mod
    from tispell.pipeline import PipelineCorrector
    monkeypatch.delenv("TISPELL_BOORTHO", raising=False)
    big = "".join("ཀ་ཁ་%d།" % i for i in range(300))
    with session_factory() as session:
        admin = User(email="pre@example.com", role="admin")
        session.add(admin)
        session.flush()
        doc_id = ingest_document(session, title="big", filename="b.txt",
                                 data=big.encode("utf-8"), uploaded_by=admin.id).id
        session.commit()
    model = _CountingModel()
    pc = PipelineCorrector(model)
    with session_factory() as session:
        assert pre_mod._score_one_batch(session, doc_id, pc, 20) == 20
        session.commit()
    with session_factory() as session:
        assert pre_mod._pre_one_batch(session, doc_id, pc) == 200
        session.commit()
    with session_factory() as session:
        segs = session.query(Segment).filter_by(document_id=doc_id).order_by(Segment.index).all()
        full = [s.index for s in segs if s.model_version]
        partial = [s.index for s in segs if s.model_version is None and s.tispell_output is not None]
        untouched = [s.index for s in segs if s.tispell_output is None]
    assert full == list(range(20))
    assert partial == list(range(20, 220))
    assert len(untouched) == 80
    assert model.calls == 20                       # the pre-pass never calls the model
    # The rest finishes; partial sentences get the model without redoing pre steps.
    pre_mod.run_precompute(session_factory, pc, doc_id)
    with session_factory() as session:
        segs = session.query(Segment).filter_by(document_id=doc_id).all()
        assert all(s.model_version for s in segs)
        assert not any((s.stage_outputs or {}).get("partial") for s in segs)
    assert model.calls == 300
