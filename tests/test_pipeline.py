"""The review pipeline: abbreviation, variants -> byT5 -> archaic -> particles.

Three groups:

* flag OFF (the default): behaves as before BoOrtho (passthrough placeholders, the
  old ``tibetan-particles`` step) and never imports BoOrtho;
* flag ON with a fake BoOrtho adapter: order, change-log storage, versions, the
  exports, error handling — no real lexicons needed;
* flag ON with the REAL BoOrtho package (skipped when it is not installed):
  real lexicon replacements, ``protect=True`` suggestions, a missing tokenizer.

The byT5 step is always a recording stand-in: no model, GPU or network.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from tispell import boortho_steps, normalize, pipeline, rules
from tispell.app import create_app
from tispell.auth import DEV_USER_HEADER
from tispell.corrector import FakeCorrector
from tispell.db.engine import create_all, make_engine
from tispell.db.models import Document, Segment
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


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(boortho_steps.FLAG_ENV, raising=False)
    monkeypatch.delenv(pipeline.STEPS_ENV, raising=False)
    monkeypatch.delenv(pipeline.ENABLED_ENV, raising=False)
    boortho_steps.reset()
    yield
    boortho_steps.reset()


MARKS = {"abbreviation": "<abbr>", "variants": "<var>", "archaic": "<arch>",
         "particles": "<part>"}


@pytest.fixture
def fake_boortho(monkeypatch):
    """Flag ON, with an adapter that appends a visible marker per step."""
    monkeypatch.setenv(boortho_steps.FLAG_ENV, "1")
    calls = []

    def run_step(step, text):
        calls.append((step, text))
        mark = MARKS[step]
        log = [{"id": 1, "start": len(text), "end": len(text), "source": "",
                "target": mark, "replacement_type": "archaic" if step == "archaic" else step,
                "entry": ({"group": "genitive"} if step == "particles"
                          else {"lexicon": "fake.tsv", "row": 2}),
                "status": "applied", "builds_on": None}]
        return text + mark, log

    monkeypatch.setattr(boortho_steps, "run_step", run_step)
    monkeypatch.setattr(boortho_steps, "version", lambda: "9.9.9")
    monkeypatch.setattr(boortho_steps, "check_ready", lambda: {"version": "9.9.9"})
    return calls


# --------------------------------------------------------------------------
# flag OFF (default): unchanged behaviour
# --------------------------------------------------------------------------
def test_flag_is_off_by_default_and_steps_are_passthrough():
    assert boortho_steps.enabled() is False
    for step in normalize.NORMALIZE_STEPS:
        assert normalize.normalize_step("ཀ་ཁ།", step) == "ཀ་ཁ།"
    with pytest.raises(ValueError):
        normalize.normalize_step("ཀ", "alt_spell")      # old name is gone


def test_flag_off_uses_the_old_particles_package_and_never_calls_boortho(monkeypatch):
    monkeypatch.setattr(boortho_steps, "run_step",
                        lambda *a, **k: pytest.fail("BoOrtho must not run"))
    calls = []
    monkeypatch.setattr(rules, "fix_particles", lambda t: calls.append(t) or t + "<old>")
    model = RecordingByt5()
    out = PipelineCorrector(model).correct("ཀ")
    assert model.seen == ["ཀ"]                       # byT5 saw the raw text
    assert calls == ["ཀB"]                           # old particle step, last
    assert out["corrected_text"] == "ཀB<old>"
    assert all("change_log" not in s for s in out["stage_outputs"]["stages"])
    assert out["stage_outputs"]["boortho_version"] is None


def test_flag_off_version_stamp_has_no_boortho_tag():
    pc = PipelineCorrector(RecordingByt5(), steps=["byt5"])
    assert pc.model_version == "norm-pipeline-v1|rec-byt5"


# --------------------------------------------------------------------------
# flag ON (fake adapter): order, logs, stamps
# --------------------------------------------------------------------------
def test_order_byt5_sees_pre_steps_and_particles_run_last(fake_boortho):
    model = RecordingByt5()
    out = PipelineCorrector(model).correct("ཀ")

    assert model.seen == ["ཀ<abbr><var>"]                         # byT5 after the two pre steps
    assert [c[0] for c in fake_boortho] == ["abbreviation", "variants", "archaic", "particles"]
    assert fake_boortho[2] == ("archaic", "ཀ<abbr><var>B")        # archaic runs on byT5 output
    assert fake_boortho[3] == ("particles", "ཀ<abbr><var>B<arch>")  # particles LAST
    assert out["corrected_text"] == "ཀ<abbr><var>B<arch><part>"
    assert out["confidence"] == 0.5


def test_change_logs_are_kept_per_stage_with_their_own_input(fake_boortho):
    out = PipelineCorrector(RecordingByt5()).correct("ཀ")
    so = out["stage_outputs"]
    stages = {s["step"]: s for s in so["stages"]}
    assert "change_log" not in stages["byt5"]                     # the model has no BoOrtho log
    # Each log's offsets are relative to THAT step's input = previous stage output.
    assert stages["variants"]["change_log"][0]["start"] == len("ཀ<abbr>")
    assert stages["archaic"]["change_log"][0]["start"] == len("ཀ<abbr><var>B")
    assert so["boortho_version"] == "9.9.9"
    assert so["byt5_input"] == "ཀ<abbr><var>"


def test_version_stamp_names_boortho_and_fits_the_column(fake_boortho):
    pc = PipelineCorrector(RecordingByt5(), steps=["byt5"])
    assert pc.model_version == "norm-pipeline-v1+boortho9.9.9|rec-byt5"
    assert len(pc.model_version) <= 100


def test_boortho_error_propagates_and_is_not_skipped(monkeypatch):
    monkeypatch.setenv(boortho_steps.FLAG_ENV, "1")

    def boom(step, text):
        raise boortho_steps.BoOrthoError("botok is not available")
    monkeypatch.setattr(boortho_steps, "run_step", boom)
    model = RecordingByt5()
    with pytest.raises(boortho_steps.BoOrthoError, match="botok"):
        PipelineCorrector(model).correct("ཀ")
    assert model.seen == []          # failed BEFORE the model; nothing was skipped


# --------------------------------------------------------------------------
# generic pipeline behaviour
# --------------------------------------------------------------------------
def test_works_end_to_end_with_the_fake_model():
    out = PipelineCorrector(FakeCorrector()).correct("ཀ  ཁ།")
    assert out["corrected_text"]
    assert out["stage_outputs"]["byt5_input"] == "ཀ  ཁ།"


def test_steps_are_configurable_from_env(monkeypatch):
    monkeypatch.setenv(pipeline.STEPS_ENV, "byt5, particles")
    pc = PipelineCorrector(RecordingByt5())
    assert pc.steps == ["byt5", "particles"]


def test_no_byt5_step_means_no_confidence_and_no_byt5_input():
    out = PipelineCorrector(RecordingByt5(), steps=["abbreviation"]).correct("ཀ")
    assert out["confidence"] is None
    assert out["stage_outputs"]["byt5_input"] is None


def test_bad_step_lists_are_rejected():
    with pytest.raises(ValueError):
        PipelineCorrector(RecordingByt5(), steps=["byt5", "magic"])
    with pytest.raises(ValueError):
        PipelineCorrector(RecordingByt5(), steps=["byt5", "byt5"])


def test_trailing_newline_is_preserved():
    pc = PipelineCorrector(RecordingByt5(), steps=["byt5"])
    assert pc.correct("ཀ\n")["corrected_text"] == "ཀB\n"


def test_pipeline_can_be_bypassed(monkeypatch):
    monkeypatch.setenv(pipeline.ENABLED_ENV, "0")
    assert isinstance(pipeline.default_pipeline_corrector(), FakeCorrector)
    monkeypatch.setenv(pipeline.ENABLED_ENV, "1")
    assert isinstance(pipeline.default_pipeline_corrector(), PipelineCorrector)


# --------------------------------------------------------------------------
# storage, failure message, exports (full HTTP flow, fake adapter)
# --------------------------------------------------------------------------
@pytest.fixture
def pclient(session_factory, fake_boortho, monkeypatch):
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "boss@example.com")
    app = create_app(session_factory=session_factory,
                     corrector=PipelineCorrector(FakeCorrector()))
    with TestClient(app) as c:
        yield c


def _upload(client, text="ཀ་ཁ།ག་ང།", headers=ALICE):
    up = client.post("/api/documents",
                     files={"file": ("d.txt", text.encode("utf-8"))},
                     data={"title": "t"}, headers=headers)
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    return doc_id, client.get("/api/documents/%d/segments" % doc_id,
                              headers=headers).json()["segments"]


def _jsonl(text):
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def test_precompute_stores_stage_outputs_change_logs_and_version(pclient, session_factory):
    _, segs = _upload(pclient)
    assert segs[0]["model_version"].startswith("norm-pipeline-v1+boortho9.9.9|")
    with session_factory() as s:
        seg = s.get(Segment, segs[0]["id"])
        assert seg.stage_outputs["byt5_input"] == seg.original_text + "<abbr><var>"
        steps = [st["step"] for st in seg.stage_outputs["stages"]]
        assert steps == pipeline.DEFAULT_STEPS
        assert seg.stage_outputs["stages"][0]["change_log"][0]["target"] == "<abbr>"
        # The reviewer still diffs RAW upload -> final pipeline output.
        assert seg.tispell_output.endswith("<arch><part>")


def test_a_boortho_failure_fails_the_document_with_the_message(
        session_factory, monkeypatch):
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "boss@example.com")
    monkeypatch.setenv(boortho_steps.FLAG_ENV, "1")

    def boom(step, text):
        raise boortho_steps.BoOrthoError("BoOrtho has no word tokenizer (botok)")
    monkeypatch.setattr(boortho_steps, "run_step", boom)
    monkeypatch.setattr(boortho_steps, "check_ready", lambda: {"version": "x"})
    app = create_app(session_factory=session_factory,
                     corrector=PipelineCorrector(FakeCorrector()))
    with TestClient(app) as c:
        up = c.post("/api/documents",
                    files={"file": ("d.txt", "ཀ་ཁ།".encode())},
                    data={"title": "t"}, headers=ALICE)
        doc_id = up.json()["id"]
        st = c.get("/api/documents/%d/status" % doc_id, headers=ALICE).json()
    assert st["status"] == "failed"
    assert "no word tokenizer" in st["status_detail"]
    assert "BoOrthoError" in st["status_detail"]


def test_status_detail_is_cleared_when_a_document_is_rescored_ok(
        session_factory, fake_boortho):
    from tispell.precompute import run_precompute
    app = create_app(session_factory=session_factory,
                     corrector=PipelineCorrector(FakeCorrector()))
    with TestClient(app) as c:
        doc_id, _ = _upload(c)
    with session_factory() as s:
        d = s.get(Document, doc_id)
        d.status, d.status_detail = "failed", "old error"
        s.commit()
    run_precompute(session_factory, PipelineCorrector(FakeCorrector()), doc_id)
    with session_factory() as s:
        d = s.get(Document, doc_id)
        assert d.status == "ready" and d.status_detail is None


def test_health_reports_boortho_state(pclient):
    body = pclient.get("/health").json()
    assert body["boortho"] == {"enabled": True, "status": "ready",
                               "error": None, "version": "9.9.9"}


def test_health_shows_the_startup_error_when_boortho_is_unusable(
        session_factory, monkeypatch):
    monkeypatch.setenv(boortho_steps.FLAG_ENV, "1")

    def bad():
        raise boortho_steps.BoOrthoError("BoOrtho is not installed")
    monkeypatch.setattr(boortho_steps, "check_ready", bad)
    app = create_app(session_factory=session_factory, corrector=FakeCorrector())
    with TestClient(app) as c:
        b = c.get("/health").json()["boortho"]
    assert b["status"] == "error" and "not installed" in b["error"]


def test_health_says_off_when_flag_is_off(session_factory):
    app = create_app(session_factory=session_factory, corrector=FakeCorrector())
    with TestClient(app) as c:
        assert c.get("/health").json()["boortho"]["status"] == "off"


def test_training_export_pairs_byt5_input_with_final_text(pclient):
    _, segs = _upload(pclient)
    pclient.post("/api/segments/%d/review" % segs[0]["id"],
                 json={"action": "edit", "final_text": "ཀ་ཁ་ཀྱི།"}, headers=ALICE)
    row = _jsonl(pclient.get("/api/admin/export.jsonl", headers=ADMIN).text)[0]
    assert row["original_text"] == segs[0]["original_text"]
    assert row["byt5_input"] == segs[0]["original_text"] + "<abbr><var>"
    assert row["final_text"] == "ཀ་ཁ་ཀྱི།"


def test_step_feedback_uses_the_real_change_records(pclient):
    # Double space: the stand-in model collapses it, so the byT5 step has a diff.
    _, segs = _upload(pclient, text="ཀ  ཁ།ག་ང།")
    original = segs[0]["original_text"]
    # Reviewer keeps the abbreviation + variant marks, drops archaic + particles.
    pclient.post("/api/segments/%d/review" % segs[0]["id"],
                 json={"action": "edit", "final_text": original + "<abbr><var>B"},
                 headers=ALICE)
    rows = [r for r in _jsonl(pclient.get(
        "/api/admin/step-feedback.jsonl", headers=ADMIN).text)
        if r["segment_id"] == segs[0]["id"]]
    by_step = {r["step"]: r for r in rows}
    assert by_step["abbreviation"]["retained_in_final"] is True
    assert by_step["variants"]["retained_in_final"] is True
    assert by_step["archaic"]["retained_in_final"] is False
    assert by_step["particles"]["retained_in_final"] is False
    # Real record fields are carried through.
    assert by_step["particles"]["entry"] == {"group": "genitive"}
    assert by_step["particles"]["status"] == "applied"
    assert by_step["abbreviation"]["entry"] == {"lexicon": "fake.tsv", "row": 2}
    assert by_step["abbreviation"]["boortho_version"] == "9.9.9"
    # The model step has no BoOrtho log: it falls back to the diff rows.
    assert "byt5" in by_step and "record_id" not in by_step["byt5"]


def test_step_feedback_is_admin_only(pclient):
    assert pclient.get("/api/admin/step-feedback.jsonl", headers=ALICE).status_code == 403


def test_old_segments_without_audit_trail_export_raw_text_as_byt5_input(
        client, monkeypatch):
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "boss@example.com")
    up = client.post("/api/documents",
                     files={"file": ("d.txt", "ཀ་ཁ།".encode("utf-8"))},
                     data={"title": "t"}, headers=ALICE)
    segs = client.get("/api/documents/%d/segments" % up.json()["id"],
                      headers=ALICE).json()["segments"]
    client.post("/api/segments/%d/review" % segs[0]["id"],
                json={"action": "accept"}, headers=ALICE)
    rows = _jsonl(client.get("/api/admin/export.jsonl", headers=ADMIN).text)
    assert rows[0]["byt5_input"] == rows[0]["original_text"]


# --------------------------------------------------------------------------
# schema: adding columns to a database created before this feature
# --------------------------------------------------------------------------
def test_create_all_adds_missing_columns_to_existing_tables():
    from sqlalchemy import inspect, text
    eng = make_engine("sqlite+pysqlite:///:memory:")
    create_all(eng)
    try:
        with eng.begin() as conn:
            conn.execute(text("ALTER TABLE segments DROP COLUMN stage_outputs"))
            conn.execute(text("ALTER TABLE documents DROP COLUMN status_detail"))
    except Exception:  # pragma: no cover - very old SQLite
        pytest.skip("SQLite too old to DROP COLUMN")
    insp = inspect(eng)
    assert "stage_outputs" not in {c["name"] for c in insp.get_columns("segments")}
    assert "status_detail" not in {c["name"] for c in insp.get_columns("documents")}
    create_all(eng)
    insp = inspect(eng)
    assert "stage_outputs" in {c["name"] for c in insp.get_columns("segments")}
    assert "status_detail" in {c["name"] for c in insp.get_columns("documents")}
    create_all(eng)  # idempotent
    eng.dispose()


# --------------------------------------------------------------------------
# REAL BoOrtho (skipped when the package is not installed)
# --------------------------------------------------------------------------
@pytest.fixture
def real_boortho(monkeypatch):
    pytest.importorskip("boortho")
    pytest.importorskip("botok")
    monkeypatch.setenv(boortho_steps.FLAG_ENV, "1")
    boortho_steps.reset()
    return boortho_steps


def test_real_check_ready_loads_segmenter_and_all_lexicons(real_boortho):
    info = real_boortho.check_ready()
    assert info["version"]


def test_real_steps_replace_and_log(real_boortho):
    text, log = real_boortho.run_step("archaic", "ཀོར་ཙེ་ཡིན།")
    assert text == "ཀོར་ཚེ་ཡིན།"
    rec = log[0]
    assert (rec["source"], rec["target"]) == ("ཀོར་ཙེ", "ཀོར་ཚེ")
    assert rec["replacement_type"] == "archaic" and rec["status"] == "applied"
    assert rec["entry"]["lexicon"].endswith("archaic.tsv")
    assert (rec["start"], rec["end"]) == (0, 6)

    text, log = real_boortho.run_step("variants", "ཀ་ཆ་ཡིན།")
    assert text == "ཀ་ཅ་ཡིན།" and log[0]["replacement_type"] == "variant-spelling"


def test_real_particles_use_protect_true_so_quoted_swaps_are_only_suggested(real_boortho):
    text, log = real_boortho.run_step(
        "particles", "“བོད་གྱི་སྐད་ཡིག།” ཞེས་བཤད། བོད་གྱི་ཡུལ།")
    assert [r["status"] for r in log] == ["suggested", "applied"]
    assert text == "“བོད་གྱི་སྐད་ཡིག།” ཞེས་བཤད། བོད་ཀྱི་ཡུལ།"   # quote untouched
    assert log[0]["entry"] == {"group": "genitive"}


def test_real_full_pipeline_chains_with_offsets_relative_to_each_input(real_boortho):
    model = RecordingByt5()
    out = PipelineCorrector(model).correct("ཀ་ཆ་ཡིན།ཀོར་ཙེ་ཡིན།")
    stages = {s["step"]: s for s in out["stage_outputs"]["stages"]}
    assert model.seen == ["ཀ་ཅ་ཡིན།ཀོར་ཙེ་ཡིན།"]               # variants ran before byT5
    assert stages["variants"]["change_log"][0]["target"] == "ཀ་ཅ"
    # byT5 appended 'B'; archaic then runs on that output and logs against it.
    arch = stages["archaic"]
    assert arch["change_log"][0]["source"] == "ཀོར་ཙེ"
    prev_output = stages["byt5"]["output"]
    rec = arch["change_log"][0]
    assert prev_output[rec["start"]:rec["end"]] == "ཀོར་ཙེ"     # re-readable against its input
    assert "ཀོར་ཚེ" in out["corrected_text"]


def test_real_missing_tokenizer_is_a_clear_error_not_a_guess(real_boortho, monkeypatch):
    import boortho
    boortho_steps.reset()

    def none_available():
        raise boortho.SegmenterUnavailableError("no tokenizer backend is installed")
    monkeypatch.setattr(boortho, "default_segmenter", none_available)
    with pytest.raises(boortho_steps.BoOrthoError) as ei:
        boortho_steps.run_step("archaic", "ཀོར་ཙེ་ཡིན།")
    msg = str(ei.value)
    assert "botok" in msg and "pip install botok" in msg
    with pytest.raises(boortho_steps.BoOrthoError):
        boortho_steps.check_ready()


def test_missing_boortho_package_gives_install_instructions(monkeypatch):
    monkeypatch.setenv(boortho_steps.FLAG_ENV, "1")
    import builtins
    real_import = builtins.__import__

    def no_boortho(name, *a, **k):
        if name == "boortho":
            raise ImportError("No module named 'boortho'")
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_boortho)
    with pytest.raises(boortho_steps.BoOrthoError, match="not installed"):
        boortho_steps.run_step("archaic", "ཀ")


# --------------------------------------------------------------------------
# review screen data: BoOrtho records flattened per segment
# --------------------------------------------------------------------------
def test_segments_api_exposes_norm_changes_for_the_review_screen(pclient):
    _, segs = _upload(pclient)
    recs = segs[0]["norm_changes"]
    assert [r["step"] for r in recs] == ["abbreviation", "variants", "archaic", "particles"]
    assert recs[0]["status"] == "applied" and recs[0]["target"] == "<abbr>"
    assert recs[3]["entry"] == {"group": "genitive"}


def test_norm_changes_is_empty_without_boortho(client):
    up = client.post("/api/documents",
                     files={"file": ("d.txt", "ཀ་ཁ།".encode("utf-8"))},
                     data={"title": "t"}, headers=ALICE)
    segs = client.get("/api/documents/%d/segments" % up.json()["id"],
                      headers=ALICE).json()["segments"]
    assert segs[0]["norm_changes"] == []
    assert pipeline.norm_changes(None) == []


# --------------------------------------------------------------------------
# A sentence that starts on a new line (leading whitespace)
# --------------------------------------------------------------------------
def test_the_model_never_sees_or_drops_surrounding_whitespace():
    """A sentence that starts with a line break keeps it; the model only gets
    the words, so dropping the line break can no longer show as a change."""
    class StripsWhitespace:
        model_version = "strip-0"
        seen = []

        def correct(self, text):
            self.seen.append(text)
            return {"corrected_text": text.strip(), "confidence": None}

    m = StripsWhitespace()
    pc = PipelineCorrector(m, steps=["byt5"])
    assert pc.correct("\nཀ་ཁ།")["corrected_text"] == "\nཀ་ཁ།"
    assert pc.correct("  ཀ་ཁ། \n")["corrected_text"] == "  ཀ་ཁ། \n"
    assert m.seen == ["ཀ་ཁ།", "ཀ་ཁ།"]
    assert pc.correct("\n")["corrected_text"] == "\n"     # nothing to send


def test_real_boortho_fixes_a_word_at_the_start_of_a_new_line(real_boortho):
    """BoOrtho on its own misses a word right after leading whitespace; the
    same abbreviation must be expanded in both sentences, with offsets that
    still point into the text the step was given."""
    for text in ["ཅད་ཀུནོམས་ཀྱི།", "\nཀུནོམས་ཀྱི།", "\n  ཀུནོམས་ཀྱི། \n"]:
        out, log = real_boortho.run_step("abbreviation", text)
        assert "ཀུན་འཇོམས" in out, text
        assert len(log) == 1
        assert text[log[0]["start"]:log[0]["end"]] == "ཀུནོམས"
    out, _ = real_boortho.run_step("abbreviation", "\n  ཀུནོམས་ཀྱི། \n")
    assert out.startswith("\n  ") and out.endswith(" \n")
