"""BoOrtho's suggested records as one-click choices: where they are located, and
what the reviewer's feedback on them looks like in the export."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from tispell import boortho_steps, pipeline
from tispell.app import create_app
from tispell.auth import DEV_USER_HEADER
from tispell.corrector import FakeCorrector
from tispell.db.engine import create_all, make_engine
from tispell.db.models import Review
from tispell.pipeline import PipelineCorrector
from tispell.suggestions import clean_feedback, record_key, resolve_suggestions

ADMIN = {DEV_USER_HEADER: "boss@example.com"}
ALICE = {DEV_USER_HEADER: "alice@example.com"}


def rec(step, source, target, start, status="suggested", rid=1, rtype="variant-spelling"):
    return {"id": rid, "start": start, "end": start + len(source), "source": source,
            "target": target, "replacement_type": rtype,
            "entry": {"lexicon": "v.tsv", "row": 7}, "status": status,
            "builds_on": None}


def staged(*stages):
    """stage_outputs from (step, output, change_log) tuples."""
    return {"stages": [{"step": s, "output": o, "changed": True, "change_log": log}
                       if log is not None else
                       {"step": s, "output": o, "changed": True}
                       for s, o, log in stages]}


# --------------------------------------------------------------------------
# locating a suggestion in the original text
# --------------------------------------------------------------------------
def test_a_plain_suggestion_is_located_and_keeps_the_trailing_tsheg():
    original = "ཉེ་ཞར་བབག།"
    out = staged(("variants", original, [rec("variants", "ཞར", "ཞོར", 3)]))
    [s] = resolve_suggestions(original, out)
    assert (s["step"], s["source"], s["target"]) == ("variants", "ཞར", "ཞོར")
    assert original[s["orig_start"]:s["orig_end"]] == "ཞར་" == s["word"]
    assert s["replacement"] == "ཞོར་"                     # tsheg kept
    assert s["key"] == "variants:1"


def test_offsets_moved_by_an_earlier_stage_still_land_on_the_right_word():
    original = "ཀུནའ་ཉེ་ཞར་བབག།"
    expanded = "ཀུན་དགའ་ཉེ་ཞར་བབག།"                      # abbreviation made it longer
    start = expanded.index("ཞར")
    assert start != original.index("ཞར")                  # the offset really moved
    out = staged(
        ("abbreviation", expanded, [rec("abbreviation", "ཀུནའ", "ཀུན་དགའ", 0,
                                        status="applied", rtype="abbreviation")]),
        ("variants", expanded, [rec("variants", "ཞར", "ཞོར", start)]),
    )
    [s] = resolve_suggestions(original, out)
    assert original[s["orig_start"]:s["orig_end"]] == "ཞར་"
    assert s["orig_start"] == original.index("ཞར")


def test_model_text_before_the_word_shifts_it_and_is_aligned_through():
    original = "ཀ་ཁ་ཞར་ག།"
    after_model = "ཀ་ཁ་ག་ང་ཞར་ག།"                          # the model inserted text before it
    out = staged(
        ("byt5", after_model, None),
        ("archaic", after_model, [rec("archaic", "ཞར", "ཞོར", after_model.index("ཞར"),
                                      rtype="archaic")]),
    )
    [s] = resolve_suggestions(original, out)
    assert original[s["orig_start"]:s["orig_end"]] == "ཞར་"


def test_two_suggestions_on_one_word_are_both_returned():
    original = "ཞར་ག།"
    out = staged(
        ("variants", original, [rec("variants", "ཞར", "ཞོར", 0)]),
        ("archaic", original, [rec("archaic", "ཞར", "ཞར་པ", 0, rtype="archaic")]),
    )
    got = resolve_suggestions(original, out)
    assert [g["key"] for g in got] == ["variants:1", "archaic:1"]
    assert {g["replacement"] for g in got} == {"ཞོར་", "ཞར་པ་"}


def test_a_multi_syllable_source_covers_the_whole_run_of_words():
    original = "ག་ཀ་ཆ་ང།"
    out = staged(("variants", original, [rec("variants", "ཀ་ཆ", "ཀ་ཅ", 2)]))
    [s] = resolve_suggestions(original, out)
    assert original[s["orig_start"]:s["orig_end"]] == "ཀ་ཆ་"
    assert s["replacement"] == "ཀ་ཅ་"


def test_applied_records_are_not_suggestions():
    original = "ཀ་ཆ།"
    out = staged(("variants", "ཀ་ཅ།", [rec("variants", "ཀ་ཆ", "ཀ་ཅ", 0, status="applied")]))
    assert resolve_suggestions(original, out) == []


def test_skipped_when_a_later_stage_already_changed_that_word():
    original = "ཉེ་ཞར་བབག།"
    after_model = "ཉེ་ཞོར་བབག།"                            # the model rewrote the word
    out = staged(
        ("variants", original, [rec("variants", "ཞར", "ཞོར", 3)]),
        ("byt5", after_model, None),
    )
    assert resolve_suggestions(original, out) == []


def test_skipped_when_another_applied_step_touched_the_same_word():
    original = "ཞར་ག།"
    out = staged(
        ("variants", original, [rec("variants", "ཞར", "ཞོར", 0)]),
        ("archaic", "ཞར་ཀ།", [rec("archaic", "ག", "ཀ", 3, status="applied", rtype="archaic")]),
    )
    # The suggested word ཞར་ is intact, but ག། changed: only the suggested word counts.
    assert len(resolve_suggestions(original, out)) == 1
    out = staged(
        ("variants", original, [rec("variants", "ཞར", "ཞོར", 0)]),
        ("archaic", "ཞིར་ག།", [rec("archaic", "ཞར", "ཞིར", 0, status="applied", rtype="archaic")]),
    )
    assert resolve_suggestions(original, out) == []


def test_skipped_when_the_offsets_do_not_match_the_text():
    original = "ཉེ་ཞར་བབག།"
    assert resolve_suggestions(
        original, staged(("variants", original, [rec("variants", "ཞར", "ཞོར", 0)]))) == []
    assert resolve_suggestions(
        original, staged(("variants", original, [rec("variants", "ཞར", "ཞོར", 99)]))) == []
    assert resolve_suggestions(original, None) == []
    assert resolve_suggestions("", staged(("variants", "", []))) == []


def test_record_keys_are_unique_per_step_even_though_ids_repeat():
    assert record_key("variants", 1) != record_key("archaic", 1)


def test_feedback_is_validated():
    ok = [{"key": "variants:1", "outcome": "accepted"},
          {"key": "archaic:2", "outcome": "typed_other"}]
    assert clean_feedback(ok) == ok
    assert clean_feedback([{"key": "x", "outcome": "ignored"}, {"key": 3, "outcome": "accepted"},
                           "junk"]) is None
    assert clean_feedback("nope") is None and clean_feedback([]) is None


# --------------------------------------------------------------------------
# API + export, with a stand-in BoOrtho that only suggests
# --------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (boortho_steps.FLAG_ENV, pipeline.STEPS_ENV, pipeline.ENABLED_ENV):
        monkeypatch.delenv(name, raising=False)
    boortho_steps.reset()
    yield
    boortho_steps.reset()


@pytest.fixture
def sclient(session_factory, monkeypatch):
    monkeypatch.setenv(boortho_steps.FLAG_ENV, "1")
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "boss@example.com")

    def run_step(step, text):
        if step == "variants" and "ཁ" in text:
            i = text.index("ཁ")
            return text, [rec("variants", "ཁ", "ཁྱ", i)]
        return text, []

    monkeypatch.setattr(boortho_steps, "run_step", run_step)
    monkeypatch.setattr(boortho_steps, "version", lambda: "9.9.9")
    monkeypatch.setattr(boortho_steps, "check_ready", lambda: {"version": "9.9.9"})
    app = create_app(session_factory=session_factory,
                     corrector=PipelineCorrector(FakeCorrector()))
    with TestClient(app) as c:
        yield c


def _upload(client, text):
    up = client.post("/api/documents", files={"file": ("d.txt", text.encode("utf-8"))},
                     data={"title": "t"}, headers=ALICE)
    assert up.status_code == 201, up.text
    return client.get("/api/documents/%d/segments" % up.json()["id"],
                      headers=ALICE).json()["segments"]


def _outcome(client, segment_id):
    rows = [json.loads(l) for l in client.get(
        "/api/admin/step-feedback.jsonl", headers=ADMIN).text.splitlines() if l.strip()]
    [row] = [r for r in rows if r["segment_id"] == segment_id and r["step"] == "variants"]
    return row


def test_the_segments_api_returns_the_located_suggestion(sclient):
    [seg] = _upload(sclient, "ཀ་ཁ་ག།")
    [s] = seg["suggestions"]
    assert seg["original_text"][s["orig_start"]:s["orig_end"]] == "ཁ་"
    assert s["replacement"] == "ཁྱ་" and s["key"] == "variants:1"


def test_without_boortho_there_are_no_suggestions(client):
    up = client.post("/api/documents", files={"file": ("d.txt", "ཀ་ཁ།".encode("utf-8"))},
                     data={"title": "t"}, headers=ALICE)
    seg = client.get("/api/documents/%d/segments" % up.json()["id"],
                     headers=ALICE).json()["segments"][0]
    assert seg["suggestions"] == []


def test_accepting_a_suggestion_is_recorded_and_exported(sclient):
    [seg] = _upload(sclient, "ཀ་ཁ་ག།")
    r = sclient.post("/api/segments/%d/review" % seg["id"], headers=ALICE, json={
        "action": "edit", "final_text": "ཀ་ཁྱ་ག།",
        "suggestion_feedback": [{"key": "variants:1", "outcome": "accepted"}]})
    assert r.status_code == 201
    assert r.json()["suggestion_feedback"] == [{"key": "variants:1", "outcome": "accepted"}]
    row = _outcome(sclient, seg["id"])
    assert row["reviewer_outcome"] == "accepted" and row["record_key"] == "variants:1"
    assert row["status"] == "suggested" and row["retained_in_final"] is True


def test_typing_something_else_and_ignoring_are_told_apart(sclient):
    [typed] = _upload(sclient, "ཀ་ཁ་ག།")
    sclient.post("/api/segments/%d/review" % typed["id"], headers=ALICE, json={
        "action": "edit", "final_text": "ཀ་ཁེ་ག།",
        "suggestion_feedback": [{"key": "variants:1", "outcome": "typed_other"}]})
    assert _outcome(sclient, typed["id"])["reviewer_outcome"] == "typed_other"

    [ignored] = _upload(sclient, "ཀ་ཁ་ང།")
    sclient.post("/api/segments/%d/review" % ignored["id"], headers=ALICE,
                 json={"action": "keep"})
    assert _outcome(sclient, ignored["id"])["reviewer_outcome"] == "ignored"


def test_a_suggestion_that_was_never_offered_is_not_counted_as_ignored(sclient, session_factory):
    [seg] = _upload(sclient, "ཀ་ཁ་ག།")
    # Break the record so it cannot be placed: it was never clickable.
    from tispell.db.models import Segment
    with session_factory() as session:
        row = session.get(Segment, seg["id"])
        so = json.loads(json.dumps(row.stage_outputs))
        so["stages"][1]["change_log"][0]["start"] = 0
        row.stage_outputs = so
        session.commit()
    sclient.post("/api/segments/%d/review" % seg["id"], headers=ALICE, json={"action": "keep"})
    assert _outcome(sclient, seg["id"])["reviewer_outcome"] == "not_offered"


def test_a_database_made_before_this_column_gets_it_added(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    url = "sqlite+pysqlite:///%s" % (tmp_path / "old.db")
    engine = create_engine(url)
    create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE reviews DROP COLUMN suggestion_feedback"))
    assert "suggestion_feedback" not in {c["name"] for c in inspect(engine).get_columns("reviews")}
    create_all(engine)
    assert "suggestion_feedback" in {c["name"] for c in inspect(engine).get_columns("reviews")}
