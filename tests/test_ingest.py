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
