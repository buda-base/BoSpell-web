"""WylieOnnxCorrector: chunking, edge restore, round-trip guard, lazy status.

No model or ONNX runtime: the Wylie converters and the model call are replaced,
so only OUR logic is tested (the real model is checked by hand against the eval set).
"""
from __future__ import annotations

import pytest

from tispell.corrector import default_corrector
from tispell.wylie_onnx import WylieOnnxCorrector


def _ready(generate, to_wy=lambda s: "W:" + s, to_bo=lambda w: w[2:]):
    c = WylieOnnxCorrector(model_dir="/unused")
    c.status = "ready"            # skip the real loading
    c._to_wy, c._to_bo = to_wy, to_bo
    c._generate = generate
    return c


def test_chunks_are_cut_after_shad_and_each_is_corrected():
    seen = []

    def gen(chunks):
        seen.extend(chunks)
        return [w.replace("x", "y") for w in chunks]

    c = _ready(gen)
    assert c.correct("axa།bxb།")["corrected_text"] == "aya།byb།"
    assert seen == ["W:axa", "W:bxb"]      # trailing shad is NOT shown to the model


def test_trailing_tsheg_shad_and_space_are_restored_exactly():
    c = _ready(lambda ch: [w.upper() for w in ch])
    # The model's own output ending is stripped; the user's ending comes back.
    assert c._correct_text("ab་། ") == "AB་། "


def test_chunk_failing_wylie_round_trip_is_copied_through_unchanged():
    called = []
    c = _ready(lambda ch: called.append(ch) or ch,
               to_bo=lambda w: "DIFFERENT")        # round trip never matches
    assert c._correct_text("abc།") == "abc།"
    assert called == []                              # the model was never asked


def test_punctuation_only_input_never_reaches_the_model():
    c = _ready(lambda ch: pytest.fail("model should not be called"))
    assert c._correct_text("། །") == "། །"


def test_load_is_lazy_and_missing_folder_is_reported():
    c = WylieOnnxCorrector(model_dir="/definitely/not/here")
    assert c.status == "idle"                        # nothing loaded at construction
    with pytest.raises(RuntimeError):
        c.correct("ཀ།")
    assert c.status == "error" and "not found" in c.error


def test_default_corrector_uses_onnx_model_when_dir_is_set(monkeypatch):
    monkeypatch.setenv("TISPELL_ONNX_DIR", "/some/dir")
    c = default_corrector()
    assert isinstance(c, WylieOnnxCorrector) and c.status == "idle"


def test_line_breaks_never_reach_the_model_and_are_kept():
    seen = []

    def gen(chunks):
        seen.extend(chunks)
        return [w.replace("x", "y") for w in chunks]

    c = _ready(gen)
    # No shad at the end of the first line: the break must still split the chunks.
    out = c.correct("axa\nbxb།\r\ncxc\n\n")["corrected_text"]
    assert out == "aya\nbyb།\r\ncyc\n\n"
    assert seen == ["W:axa", "W:bxb", "W:cxc"]
    assert all("\n" not in s and "\r" not in s for s in seen)
