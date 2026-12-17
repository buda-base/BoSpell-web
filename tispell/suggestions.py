"""Put BoOrtho's *suggested* records where a reviewer can act on them.

A suggested record (``status == "suggested"``) is a match BoOrtho found but did
not apply. Its ``start``/``end`` point into the INPUT of the step that made it,
and the review screen edits the ORIGINAL text, so the record has to be mapped
back before it can be offered as a one-click choice.

How (chosen over mapping forward onto the final text, because the reviewer's
edits are stored against the original text, and because the byT5 stage has no
change log to map through):

1. Walk the span back from its step's input to the original, one stage at a
   time, by aligning each pair of consecutive stage texts character by
   character. The span must lie wholly inside an unchanged stretch at every
   stage, and the original text there must equal the record's ``source``.
2. Widen it to the whole word(s) the review screen shows as one piece
   (syllable plus one trailing tsheg/shad), because that is what a click edits.
3. Walk that whole word forward through every stage to the final text. If any
   stage changed any part of it (the model or an applied BoOrtho step already
   rewrote that word), the suggestion is dropped: two competing changes on one
   word would only confuse the reviewer.

Anything that cannot be located cleanly is skipped, never guessed.
"""
from __future__ import annotations

import difflib
import re
from typing import Dict, List, Optional, Tuple

# Same pieces the review screen draws as one clickable unit (splitPlain).
_PIECE = re.compile(r"[^་།༔\s\n]+[་།༔]?|\s+|\n")

OUTCOMES = ("accepted", "typed_other")


def record_key(step: str, record_id) -> str:
    """BoOrtho numbers its records per call, so ``id`` alone repeats across
    steps (every step has an ``id: 1``). Step + id is unique within a segment."""
    return "%s:%s" % (step, record_id)


def _map(a: str, b: str, start: int, end: int,
         forward: bool) -> Optional[Tuple[int, int]]:
    """Map [start, end) between texts ``a`` and ``b`` if it sits wholly inside
    one unchanged stretch; ``None`` if any part of it was altered."""
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            continue
        if forward and i1 <= start and end <= i2:
            return j1 + (start - i1), j1 + (end - i1)
        if not forward and j1 <= start and end <= j2:
            return i1 + (start - j1), i1 + (end - j1)
    return None


def resolve_suggestions(original: str, stage_outputs: Optional[dict]) -> List[Dict]:
    """The suggestions to offer for one segment, located in ``original``.

    Each item: ``key``, ``step``, ``replacement_type``, ``source``, ``target``,
    ``entry``, ``orig_start``/``orig_end`` (the word(s) the click edits) and
    ``replacement`` (that word with ``source`` swapped for ``target``).
    """
    stages = (stage_outputs or {}).get("stages") or []
    if not stages or not original:
        return []
    texts = [original] + [s["output"] for s in stages]
    out: List[Dict] = []
    for i, stage in enumerate(stages):
        for rec in stage.get("change_log") or []:
            if rec.get("status") != "suggested":
                continue
            start, end, source = rec["start"], rec["end"], rec["source"]
            if not (0 <= start < end <= len(texts[i])) or texts[i][start:end] != source:
                continue                                  # offsets do not match the text
            span: Optional[Tuple[int, int]] = (start, end)
            for j in range(i - 1, -1, -1):                # back to the original
                span = _map(texts[j], texts[j + 1], span[0], span[1], forward=False)
                if span is None:
                    break
            if span is None or original[span[0]:span[1]] != source:
                continue
            s, e = span
            pieces = [m for m in _PIECE.finditer(original)
                      if m.start() < e and m.end() > s and m.group().strip()]
            if not pieces:
                continue
            ws, we = pieces[0].start(), pieces[-1].end()
            word = original[ws:we]
            clean: Optional[Tuple[int, int]] = (ws, we)   # untouched by every stage?
            for j in range(len(stages)):
                clean = _map(texts[j], texts[j + 1], clean[0], clean[1], forward=True)
                if clean is None:
                    break
            if clean is None:
                continue                                  # already changed by a stage
            out.append({
                "key": record_key(stage["step"], rec["id"]),
                "step": stage["step"],
                "replacement_type": rec["replacement_type"],
                "source": source,
                "target": rec["target"],
                "entry": rec["entry"],
                "orig_start": ws,
                "orig_end": we,
                "word": word,
                "replacement": word[:s - ws] + rec["target"] + word[e - ws:],
            })
    return out


def clean_feedback(raw) -> Optional[List[Dict]]:
    """Validate the client's suggestion feedback: a list of ``{key, outcome}``
    with a known outcome. Anything else is dropped. ``None`` when empty."""
    if not isinstance(raw, list):
        return None
    kept = [{"key": item["key"], "outcome": item["outcome"]}
            for item in raw
            if isinstance(item, dict) and isinstance(item.get("key"), str)
            and item.get("outcome") in OUTCOMES]
    return kept or None
