"""Adapter between the review pipeline and the BoOrtho package.

BoOrtho (https://github.com/WeBuddhist/BoOrtho) is a pure, offline library: one
function per kind of spelling cleanup. It does not decide order or storage —
this backend does (see :mod:`tispell.pipeline`).

Everything here is behind the ``TISPELL_BOORTHO`` flag (off by default; with it
off the pipeline behaves exactly as before and BoOrtho is never imported).

Errors are never swallowed or "worked around": if BoOrtho or its tokenizer
(botok) is unavailable, or a lexicon is broken, :class:`BoOrthoError` is raised
with a message a person can act on. The pipeline lets it propagate, the document
is marked ``failed`` and carries that message (``documents.status_detail``).
"""
from __future__ import annotations

import dataclasses
import logging
import os
import threading
from typing import Dict, List, Optional, Tuple

log = logging.getLogger("tispell.boortho")

FLAG_ENV = "TISPELL_BOORTHO"

# Pipeline step name -> BoOrtho function name.
STEP_FUNCTIONS = {
    "abbreviation": "fix_abbreviations",
    "variants": "fix_variants",
    "archaic": "fix_archaic",
    "particles": "fix_particles",
}

# Decided with the owner: swaps inside mantras / bracketed quotes are only
# *suggested* (recorded, not applied), never silently rewritten.
PARTICLE_PROTECT = True


class BoOrthoError(RuntimeError):
    """BoOrtho could not run. The message says what to fix."""


def enabled() -> bool:
    return os.environ.get(FLAG_ENV, "").strip().lower() in ("1", "true", "yes", "on")


_lock = threading.Lock()
_run_lock = threading.Lock()
_segmenter = None


def version() -> Optional[str]:
    try:
        from importlib.metadata import version as _v
        return _v("boortho")
    except Exception:
        return None


def _import_boortho():
    try:
        import boortho
        return boortho
    except ImportError as exc:
        raise BoOrthoError(
            "BoOrtho is not installed (TISPELL_BOORTHO is on). Install it with: "
            "pip install 'boortho @ git+https://github.com/WeBuddhist/BoOrtho.git@main'"
            " (needs Python 3.10+). Original error: %s" % exc) from exc


def get_segmenter():
    """The BoOrtho segmenter, built ONCE per process and reused by every call."""
    global _segmenter
    if _segmenter is not None:
        return _segmenter
    bo = _import_boortho()
    with _lock:
        if _segmenter is None:
            try:
                _segmenter = bo.default_segmenter()
            except bo.SegmenterUnavailableError as exc:
                raise BoOrthoError(
                    "BoOrtho has no word tokenizer (botok is not available): %s. "
                    "Install it with: pip install botok. BoOrtho refuses to guess "
                    "without it, so documents will fail until this is fixed." % exc
                ) from exc
    return _segmenter


def reset() -> None:
    """Forget the cached segmenter (tests)."""
    global _segmenter
    _segmenter = None


def check_ready() -> Dict:
    """Load everything BoOrtho needs; raise :class:`BoOrthoError` if anything fails.

    Called at startup when the flag is on, so a broken install shows up in the
    log and in ``/health`` immediately, not on the first upload.
    """
    bo = _import_boortho()
    get_segmenter()
    try:
        for t in bo.REPLACEMENT_TYPES:
            bo.load_bundled_lexicon(t)
    except bo.LexiconError as exc:
        raise BoOrthoError("A BoOrtho lexicon is invalid: %s" % exc) from exc
    return {"version": version()}


def run_step(step: str, text: str) -> Tuple[str, List[dict]]:
    """Run one BoOrtho step on ``text``; return ``(new_text, change_log)``.

    ``change_log`` is a list of plain dicts (``dataclasses.asdict`` of each
    BoOrtho ``ChangeRecord``). Offsets are relative to ``text`` — the input of
    THIS call, not the original document — so keep each step's log with its own
    input (the pipeline does).
    """
    if step not in STEP_FUNCTIONS:
        raise ValueError("not a BoOrtho step: %r" % step)
    bo = _import_boortho()
    seg = get_segmenter()
    fn = getattr(bo, STEP_FUNCTIONS[step])
    # BoOrtho does not match a word at the very start of its input when that
    # input begins with whitespace (a sentence that starts on a new line), so
    # the same word was fixed in one sentence and missed in the next. Run it on
    # the text without the surrounding whitespace, then put the whitespace back
    # and shift the record offsets so they still point into ``text``.
    core = text.strip()
    lead = len(text) - len(text.lstrip())
    prefix, suffix = text[:lead], text[lead + len(core):]
    try:
        # One BoOrtho call at a time: it has not been checked for thread
        # safety, while the model calls around it may run in parallel.
        with _run_lock:
            if step == "particles":
                result = fn(core, segmenter=seg, protect=PARTICLE_PROTECT)
            else:
                result = fn(core, segmenter=seg)
    except bo.SegmenterUnavailableError as exc:
        raise BoOrthoError("BoOrtho step %r failed, tokenizer unavailable: %s"
                           % (step, exc)) from exc
    except bo.LexiconError as exc:
        raise BoOrthoError("BoOrtho step %r failed, bad lexicon: %s" % (step, exc)) from exc
    records = []
    for r in result.change_log:
        d = dataclasses.asdict(r)
        for key in ("start", "end"):
            if isinstance(d.get(key), int):
                d[key] += lead
        records.append(d)
    return prefix + result.text + suffix, records
