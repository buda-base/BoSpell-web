"""Unit tests for the parse + segmentation logic (no web/DB)."""
from __future__ import annotations

import json

import pytest

from tispell.ingest import (IngestError, SHAD, TSHEG, parse_document,
                            segment_document)


# --- parsing ---------------------------------------------------------------
def test_parse_txt_is_verbatim():
    text = "ང་ནི་སློབ་མ་ཡིན།\nབོད་སྐད།"
    parsed = parse_document("doc.txt", text.encode("utf-8"))
    assert parsed.source_format == "txt"
    assert parsed.text == text


def test_parse_json_array_of_strings():
    lines = ["ང་ནི་སློབ་མ་ཡིན།", "བོད་སྐད།"]
    parsed = parse_document("doc.json", json.dumps(lines).encode("utf-8"))
    assert parsed.source_format == "json"
    assert parsed.text == "\n".join(lines)


def test_parse_json_array_of_objects():
    payload = [{"id": 1, "text": "ཀ།"}, {"id": 2, "text": "ཁ།"}]
    parsed = parse_document("doc.json", json.dumps(payload).encode("utf-8"))
    assert parsed.text == "ཀ།\nཁ།"


def test_parse_rejects_unknown_extension():
    with pytest.raises(IngestError):
        parse_document("doc.pdf", b"x")


def test_parse_rejects_bad_json():
    with pytest.raises(IngestError):
        parse_document("doc.json", b"{not json")


def test_parse_rejects_json_object_without_text():
    with pytest.raises(IngestError):
        parse_document("doc.json", json.dumps([{"id": 1}]).encode("utf-8"))


def test_parse_rejects_bad_utf8():
    with pytest.raises(IngestError):
        parse_document("doc.txt", b"\xff\xfe\x00")


# --- segmentation ----------------------------------------------------------
def test_segments_split_on_shad_and_recombine_exactly():
    text = "ང་ནི་སློབ་མ་ཡིན།བོད་སྐད་སྦྱོང་གི་ཡོད།དགེ་རྒན་རེད།"
    segs = segment_document(text, max_chars=300)
    assert len(segs) == 3
    assert all(s.endswith(SHAD) for s in segs)
    assert "".join(segs) == text  # exact partition


def test_trailing_text_without_shad_is_kept():
    text = "ཀ།ཁ"  # second piece has no shad
    segs = segment_document(text, max_chars=300)
    assert segs == ["ཀ།", "ཁ"]
    assert "".join(segs) == text


def test_length_fallback_splits_on_newlines():
    line = "ཨ" * 10
    text = "\n".join([line, line, line])  # 32 chars, no shad
    segs = segment_document(text, max_chars=20)
    assert len(segs) == 3           # split on the two newlines
    assert all(len(s) <= 20 for s in segs)
    assert "".join(segs) == text


def test_hard_split_guarantees_manageable_segments():
    text = TSHEG.join([])  # start empty
    text = "ཀ" * 50       # no shad, no newline, no tsheg
    segs = segment_document(text, max_chars=20)
    assert all(len(s) <= 20 for s in segs)
    assert "".join(segs) == text


def test_empty_text_yields_no_segments():
    assert segment_document("", max_chars=300) == []


def test_double_shad_with_a_space_is_one_mark_not_a_segment_of_its_own():
    text = "ཀ་ཁ། །ག་ང། ། ཅ་ཆ།\nཇ་ཉ།"
    segs = segment_document(text, max_chars=300)
    assert "".join(segs) == text                      # still an exact partition
    assert segs[0] == "ཀ་ཁ། །"
    assert segs[1] == "ག་ང། །"                       # a trailing space starts the next one
    assert all(any("\u0f40" <= c <= "\u0fbc" for c in seg) for seg in segs)


def test_shads_separated_by_a_line_break_still_split():
    # Only spaces/tabs join shads; a line break is a real boundary.
    segs = segment_document("ཀ།\n།ཁ།", max_chars=300)
    assert "".join(segs) == "ཀ།\n།ཁ།"
    assert segs[0] == "ཀ།"
