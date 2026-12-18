"""Document ingest: parse an uploaded file and segment it into sentences.

TICKET 02. Two steps, kept free of any web/DB dependency so they are easy to
test in isolation and reuse:

* :func:`parse_document` turns raw uploaded bytes into a single *canonical
  text*. ``.txt`` is the decoded file as-is; ``.json`` accepts an array of
  strings OR an array of objects with a ``text`` field, and its canonical text
  is those items joined by newlines.
* :func:`segment_document` splits the canonical text into SENTENCE segments on
  the Tibetan shad ``།``, with a length-based fallback: a segment longer than
  ``max_chars`` is split further on line breaks, and (last resort) on the tsheg
  ``་`` so no segment is left unmanageable.

The segmentation is an EXACT partition: concatenating the pieces in order
reproduces the canonical text byte-for-byte, so a document recombines exactly.

:func:`ingest_document` ties the two together and persists a ``documents`` row
and its ``segments`` rows. It does NOT commit — the caller owns the transaction.
"""
from __future__ import annotations

import io
import json
import os
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from typing import List

from sqlalchemy import select

from .db.models import Document, Segment

# Tibetan punctuation used as split points.
SHAD = "།"   # U+0F0D  sentence/clause terminator
TSHEG = "་"  # U+0F0B  intersyllabic mark (last-resort split point)

# A segment longer than this (characters) triggers the length-based fallback.
# ~300 chars is a few sentences of Tibetan — comfortably reviewable while rare
# enough that normal shad-delimited sentences are never split further.
DEFAULT_MAX_SEGMENT_CHARS = 300
MAX_SEGMENT_CHARS_ENV = "TISPELL_MAX_SEGMENT_CHARS"

# Reject uploads larger than this up front.
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024  # 10 MiB

SOURCE_FORMATS = ("txt", "json", "docx")

# WordprocessingML namespace for reading .docx paragraph/run text.
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class IngestError(ValueError):
    """A problem with the uploaded file (bad format, encoding or JSON shape)."""


@dataclass
class ParsedDocument:
    source_format: str   # "txt" | "json" | "docx"
    text: str            # the canonical document text (what segments partition)


def max_segment_chars() -> int:
    raw = os.environ.get(MAX_SEGMENT_CHARS_ENV)
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_MAX_SEGMENT_CHARS


def _source_format(filename: str) -> str:
    ext = (filename or "").rsplit(".", 1)[-1].lower() if "." in (filename or "") else ""
    if ext in SOURCE_FORMATS:
        return ext
    raise IngestError(
        "Unsupported file type %r; expected a .txt, .docx or .json file."
        % (filename or ""))


def _parse_docx(data: bytes) -> str:
    """Extract the visible text of a .docx, one paragraph per line.

    Reads ``word/document.xml`` from the .docx zip and concatenates the run
    text (``<w:t>``) within each paragraph (``<w:p>``), using only the standard
    library — no python-docx/lxml dependency. Paragraphs are joined by newlines,
    which the sentence segmenter then treats as a soft break.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise IngestError("File is not a valid .docx document.") from exc
    try:
        document_xml = archive.read("word/document.xml")
    except KeyError as exc:
        raise IngestError(
            "Not a Word document (missing word/document.xml).") from exc
    try:
        root = ET.fromstring(document_xml)
    except ET.ParseError as exc:
        raise IngestError("Word document XML is malformed.") from exc

    paragraphs: List[str] = []
    for para in root.iter(_W_NS + "p"):
        runs = [node.text for node in para.iter(_W_NS + "t") if node.text]
        paragraphs.append("".join(runs))
    # Drop trailing empty paragraphs so the document doesn't end in blank lines.
    while paragraphs and not paragraphs[-1].strip():
        paragraphs.pop()
    return "\n".join(paragraphs)


def _json_lines(payload) -> List[str]:
    """Extract the text lines from a parsed JSON document.

    Accepts a plain array of strings, or an array of objects each carrying a
    ``text`` field (``content`` / ``sentence`` are also accepted as aliases).
    """
    if not isinstance(payload, list):
        raise IngestError("JSON document must be an array of strings or objects.")
    lines: List[str] = []
    for i, item in enumerate(payload):
        if isinstance(item, str):
            lines.append(item)
        elif isinstance(item, dict):
            for key in ("text", "content", "sentence"):
                if isinstance(item.get(key), str):
                    lines.append(item[key])
                    break
            else:
                raise IngestError(
                    "JSON object at index %d has no string 'text' field." % i)
        else:
            raise IngestError(
                "JSON array item at index %d must be a string or object." % i)
    return lines


def parse_document(filename: str, data: bytes) -> ParsedDocument:
    """Decode uploaded bytes into canonical text, dispatched by file extension."""
    if len(data) > MAX_DOCUMENT_BYTES:
        raise IngestError("File is too large (max %d bytes)." % MAX_DOCUMENT_BYTES)
    fmt = _source_format(filename)

    # .docx is a binary zip, not UTF-8 text — handle it before decoding.
    if fmt == "docx":
        return ParsedDocument(source_format="docx", text=_parse_docx(data))

    try:
        decoded = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise IngestError("File is not valid UTF-8.") from exc

    if fmt == "txt":
        return ParsedDocument(source_format="txt", text=decoded)

    try:
        payload = json.loads(decoded)
    except json.JSONDecodeError as exc:
        raise IngestError("File is not valid JSON.") from exc
    lines = _json_lines(payload)
    return ParsedDocument(source_format="json", text="\n".join(lines))


def _split_keep(text: str, delimiter: str) -> List[str]:
    """Partition ``text`` on ``delimiter``, keeping each delimiter (and any run
    of it) attached to the piece that precedes it. The pieces concatenate back
    to ``text`` exactly. Empty input yields no pieces.
    """
    if not text:
        return []
    d = re.escape(delimiter)
    # Tibetan often writes a double shad as "། །" (a space between). That is one
    # mark, so a run of shads separated only by spaces/tabs stays together;
    # otherwise the second shad would become a segment of its own.
    run = r"%s+(?:[ \t]*%s+)*" % (d, d) if delimiter == SHAD else r"%s+" % d
    pattern = re.compile(r"[^%s]*%s|[^%s]+" % (d, run, d))
    return pattern.findall(text)


def _enforce_limit(piece: str, delimiters: List[str], max_chars: int) -> List[str]:
    """Recursively split an over-long piece using the delimiter cascade.

    Each level keeps the delimiter attached (so concatenation is preserved). If
    no delimiter is left and the piece is still over the limit, it is hard-split
    at ``max_chars`` as a final guarantee of manageability.
    """
    if len(piece) <= max_chars:
        return [piece]
    for i, delim in enumerate(delimiters):
        parts = _split_keep(piece, delim)
        if len(parts) > 1:
            out: List[str] = []
            for part in parts:
                out.extend(_enforce_limit(part, delimiters[i + 1:], max_chars))
            return out
    # No delimiter helped — hard-split on character count (still exact concat).
    return [piece[i:i + max_chars] for i in range(0, len(piece), max_chars)]


def segment_document(text: str, max_chars: int = None) -> List[str]:
    """Split canonical text into sentence segments (shad-primary, length fallback).

    Returns the segment strings in order; their concatenation equals ``text``.
    """
    limit = max_chars if max_chars is not None else max_segment_chars()
    # A shad-delimited piece that is still too long falls back to line breaks,
    # then to the tsheg as a last resort.
    fallback = ["\n", TSHEG]
    segments: List[str] = []
    for piece in _split_keep(text, SHAD):
        segments.extend(_enforce_limit(piece, fallback, limit))
    return segments


def unique_title(session, uploaded_by, title: str) -> str:
    """Give this upload a title that is unique among the uploader's own
    documents, assigned ONCE at creation and then permanent.

    The first "demo-book" stays "demo-book"; a second becomes "demo-book (2)",
    a third "demo-book (3)", and so on. Because the suffix is baked into the
    stored title, deleting one document never renumbers the others — "demo-book
    (2)" stays "demo-book (2)" for life. A freed-up name (base deleted) is
    reused by the next upload rather than left as a gap.
    """
    base = clean_title(title) or "document"
    # Compare cleaned forms, so a title that only differs by an invisible
    # character or extra spaces ("z" vs "z\u200b" vs "z ") counts as the same.
    existing = {clean_title(t) for t in session.execute(
        select(Document.title).where(Document.uploaded_by == uploaded_by)
    ).scalars().all()}
    if base not in existing:
        return base
    n = 2
    while f"{base} ({n})" in existing:
        n += 1
    return f"{base} ({n})"


def clean_title(title) -> str:
    """A title as people read it: Unicode NFC, invisible format characters
    (zero-width space/joiners, BOM, direction marks) removed, and runs of
    whitespace collapsed to one space."""
    text = unicodedata.normalize("NFC", str(title or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return " ".join(text.split())


def ingest_document(session, title: str, filename: str, data: bytes,
                    uploaded_by=None, max_chars: int = None) -> Document:
    """Parse + segment + persist. Creates the ``documents`` row and its
    ``segments`` rows (status ``new``; segment model fields left null). The
    caller owns the transaction (no commit here)."""
    parsed = parse_document(filename, data)
    pieces = segment_document(parsed.text, max_chars)
    if not pieces:
        raise IngestError("Document has no content to segment.")

    title = unique_title(session, uploaded_by, title)
    document = Document(title=title, uploaded_by=uploaded_by, status="new")
    session.add(document)
    session.flush()  # assign document.id

    offset = 0
    for index, piece in enumerate(pieces):
        session.add(Segment(
            document_id=document.id,
            index=index,
            char_start=offset,
            original_text=piece,
        ))
        offset += len(piece)
    session.flush()
    return document
