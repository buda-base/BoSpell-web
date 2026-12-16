"""The review pipeline: normalise -> byT5 -> archaic -> particles.

No model, GPU or network: the byT5 step is a recording stand-in and the
normalisation package is a tiny fake module injected via ``sys.modules``. The
real package is not required; the placeholder (passthrough) behaviour is tested
too.
"""
from __future__ import annotations

import json
import sys
import types

import pytest
from fastapi.testclient import TestClient

from tispell import normalize, pipeline, rules
from tispell.app import create_app
from tispell.auth import DEV_USER_HEADER
from tispell.corrector import FakeCorrector
from tispell.db.engine import create_all, make_engine
from tispell.db.models import Segment
from tispell.pipeline import PipelineCorrector

ADMIN = {DEV_USER_HEADER: "boss@example.com"}
ALICE = {DEV_USER_HEADER: "alice@example.com"}


class RecordingByt5:
    """A stand-in model: records what it was given, appends 'B'."""
    model_version = "rec-byt5"

    def __init__(self):
        self.seen = []

    def correct(self, text):
        self.seen.append(text)
        return {"corrected_text": text + "B", "confidence": 0.5}


@pytest.fixture
def fake_normalizer(monkeypatch):
    """A fake 'real' package: each step appends a marker, so order is visible."""
    mod = types.ModuleType("fake_norm")

    def fake_normalize(text, steps=None):
        marks = {"abbreviation": "<abbr>", "alt_spell": "<alt>", "archaic": "<arch>"}
        for s in steps:
            text += marks[s]
        return text

    mod.normalize = fake_normalize
    monkeypatch.setitem(sys.modules, "fake_norm", mod)
    monkeypatch.setenv(normalize.MODULE_ENV, "fake_norm")
    normalize.reset_cache()
    yield mod
    normalize.reset_cache()


@pytest.fixture(autouse=True)
def _reset_normalizer_cache(monkeypatch):
    # Default: the real package is absent -> placeholder passthrough.
    monkeypatch.setenv(normalize.MODULE_ENV, "definitely_not_installed_pkg")
    monkeypatch.delenv(pipeline.STEPS_ENV, raising=False)
    monkeypatch.delenv(pipeline.ENABLED_ENV, raising=False)
    normalize.reset_cache()
    yield
    normalize.reset_cache()


# --------------------------------------------------------------------------
# placeholder
# --------------------------------------------------------------------------
def test_placeholder_is_passthrough_until_package_installed():
    assert normalize.is_installed() is False
    assert normalize.normalize("ཀ་ཁ།") == "ཀ་ཁ།"
    audit = normalize.normalize_audit("ཀ་ཁ།")
    assert [a["step"] for a in audit] == ["abbreviation", "alt_spell", "archaic"]
    assert not any(a["changed"] for a in audit)


def test_unknown_normalize_step_is_an_error():
    with pytest.raises(ValueError):
        normalize.normalize_step("ཀ", "nonsense")


def test_real_package_is_used_when_installed(fake_normalizer):
    assert normalize.is_installed() is True
    assert normalize.normalize("ཀ", steps=["alt_spell"]) == "ཀ<alt>"
    assert normalize.normalize("ཀ") == "ཀ<abbr><alt><arch>"


# --------------------------------------------------------------------------
# pipeline order
# --------------------------------------------------------------------------
def test_byt5_sees_pre_normalised_text_and_post_steps_run_after(
        fake_normalizer, monkeypatch):
    calls = []
    monkeypatch.setattr(rules, "fix_particles",
                        lambda t: calls.append(t) or t + "<part>")
    model = RecordingByt5()
    out = PipelineCorrector(model).correct("ཀ")

    assert model.seen == ["ཀ<abbr><alt>"]               # byT5 saw pre-normalised text
    assert calls == ["ཀ<abbr><alt>B<arch>"]              # particles ran LAST, after archaic
    assert out["corrected_text"] == "ཀ<abbr><alt>B<arch><part>"
    assert out["confidence"] == 0.5
    so = out["stage_outputs"]
    assert so["byt5_input"] == "ཀ<abbr><alt>"
    assert [s["step"] for s in so["stages"]] == pipeline.DEFAULT_STEPS
    assert all(s["changed"] for s in so["stages"])


def test_works_end_to_end_with_placeholders():
    out = PipelineCorrector(FakeCorrector()).correct("ཀ  ཁ།")
    assert out["corrected_text"]                        # byT5 fake still ran
    assert out["stage_outputs"]["byt5_input"] == "ཀ  ཁ།"  # placeholders changed nothing


def test_steps_are_configurable_from_env(monkeypatch):
    monkeypatch.setenv(pipeline.STEPS_ENV, "byt5, particles")
    model = RecordingByt5()
    pc = PipelineCorrector(model)
    assert pc.steps == ["byt5", "particles"]
    assert [s["step"] for s in pc.correct("ཀ")["stage_outputs"]["stages"]] == [
        "byt5", "particles"]


def test_no_byt5_step_means_no_confidence_and_no_byt5_input():
    out = PipelineCorrector(RecordingByt5(), steps=["abbreviation"]).correct("ཀ")
    assert out["confidence"] is None
    assert out["stage_outputs"]["byt5_input"] is None


def test_bad_step_lists_are_rejected():
    with pytest.raises(ValueError):
        PipelineCorrector(RecordingByt5(), steps=["byt5", "magic"])
    with pytest.raises(ValueError):
        PipelineCorrector(RecordingByt5(), steps=["byt5", "byt5"])


def test_trailing_newline_is_preserved_and_version_is_stamped():
    pc = PipelineCorrector(RecordingByt5(), steps=["byt5"])
    assert pc.correct("ཀ\n")["corrected_text"] == "ཀB\n"
    assert pc.model_version == "norm-pipeline-v0|rec-byt5"
    assert len(pc.model_version) <= 100


def test_pipeline_can_be_bypassed(monkeypatch):
    monkeypatch.setenv(pipeline.ENABLED_ENV, "0")
    assert isinstance(pipeline.default_pipeline_corrector(), FakeCorrector)
    monkeypatch.setenv(pipeline.ENABLED_ENV, "1")
    assert isinstance(pipeline.default_pipeline_corrector(), PipelineCorrector)


# --------------------------------------------------------------------------
# storage + exports (full HTTP flow)
# --------------------------------------------------------------------------
@pytest.fixture
def pclient(session_factory, fake_normalizer, monkeypatch):
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "boss@example.com")
    app = create_app(session_factory=session_factory,
                     corrector=PipelineCorrector(FakeCorrector()))
    with TestClient(app) as c:
        yield c


def _upload(client, text="ཀ་ཁ།ག་ང།"):
    up = client.post("/api/documents",
                     files={"file": ("d.txt", text.encode("utf-8"))},
                     data={"title": "t"}, headers=ALICE)
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    return doc_id, client.get("/api/documents/%d/segments" % doc_id,
                              headers=ALICE).json()["segments"]


def _jsonl(text):
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def test_precompute_stores_stage_outputs_and_version(pclient, session_factory):
    _, segs = _upload(pclient)
    assert segs[0]["model_version"].startswith("norm-pipeline-v0|")
    with session_factory() as s:
        seg = s.get(Segment, segs[0]["id"])
        assert seg.stage_outputs["byt5_input"] == seg.original_text + "<abbr><alt>"
        assert [st["step"] for st in seg.stage_outputs["stages"]] == pipeline.DEFAULT_STEPS
        # The reviewer still diffs RAW upload -> final pipeline output.
        assert seg.original_text == segs[0]["original_text"]
        assert seg.tispell_output.endswith("<arch>")


def test_training_export_pairs_byt5_input_with_final_text(pclient):
    _, segs = _upload(pclient)
    pclient.post("/api/segments/%d/review" % segs[0]["id"],
                 json={"action": "edit", "final_text": "ཀ་ཁ་ཀྱི།"}, headers=ALICE)
    rows = _jsonl(pclient.get("/api/admin/export.jsonl", headers=ADMIN).text)
    row = rows[0]
    assert row["original_text"] == segs[0]["original_text"]
    assert row["byt5_input"] == segs[0]["original_text"] + "<abbr><alt>"
    assert row["final_text"] == "ཀ་ཁ་ཀྱི།"


def test_step_feedback_reports_what_each_step_changed_and_if_kept(pclient):
    _, segs = _upload(pclient)
    # Reviewer 'edit's to a text that drops the archaic marker but keeps abbr.
    original = segs[0]["original_text"]
    pclient.post("/api/segments/%d/review" % segs[0]["id"],
                 json={"action": "edit", "final_text": original + "<abbr><alt>"},
                 headers=ALICE)
    rows = _jsonl(pclient.get("/api/admin/step-feedback.jsonl", headers=ADMIN).text)
    by_step = {r["step"]: r for r in rows if r["segment_id"] == segs[0]["id"]}
    assert set(by_step) >= {"abbreviation", "alt_spell", "archaic"}
    assert by_step["abbreviation"]["changes"][0]["retained_in_final"] is True
    assert by_step["archaic"]["changes"][0]["retained_in_final"] is False


def test_step_feedback_is_admin_only(pclient):
    assert pclient.get("/api/admin/step-feedback.jsonl", headers=ALICE).status_code == 403


def test_old_segments_without_audit_trail_export_raw_text_as_byt5_input(
        client):
    up = client.post("/api/documents",
                     files={"file": ("d.txt", "ཀ་ཁ།".encode("utf-8"))},
                     data={"title": "t"}, headers=ALICE)
    segs = client.get("/api/documents/%d/segments" % up.json()["id"],
                      headers=ALICE).json()["segments"]
    client.post("/api/segments/%d/review" % segs[0]["id"],
                json={"action": "accept"}, headers=ALICE)
    # `client` uses the bare fake corrector -> no stage_outputs.
    import os
    os.environ["TISPELL_ADMIN_EMAILS"] = "boss@example.com"
    try:
        rows = _jsonl(client.get("/api/admin/export.jsonl", headers=ADMIN).text)
    finally:
        del os.environ["TISPELL_ADMIN_EMAILS"]
    assert rows[0]["byt5_input"] == rows[0]["original_text"]


# --------------------------------------------------------------------------
# schema: adding the column to a database created before this feature
# --------------------------------------------------------------------------
def test_create_all_adds_missing_column_to_existing_table():
    eng = make_engine("sqlite+pysqlite:///:memory:")
    create_all(eng)
    from sqlalchemy import inspect, text
    try:
        with eng.begin() as conn:
            conn.execute(text("ALTER TABLE segments DROP COLUMN stage_outputs"))
    except Exception:  # pragma: no cover - very old SQLite
        pytest.skip("SQLite too old to DROP COLUMN")
    assert "stage_outputs" not in {c["name"] for c in inspect(eng).get_columns("segments")}
    create_all(eng)
    assert "stage_outputs" in {c["name"] for c in inspect(eng).get_columns("segments")}
    create_all(eng)  # idempotent
    eng.dispose()
