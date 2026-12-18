"""The review pipeline: normalise -> byT5 -> normalise -> particle fix.

::

    raw text
      -> abbreviation        (BoOrtho)
      -> variants            (BoOrtho)
      -> byt5                (the model: Modal / local; the ``Corrector`` seam)
      -> archaic             (BoOrtho)
      -> particles           (BoOrtho fix_particles; LAST, so it repairs any
                              particle the archaic step changed)

With ``TISPELL_BOORTHO`` off (the default) the four non-model steps are the old
behaviour instead: passthrough placeholders, and the ``tibetan-particles``
package for ``particles``. BoOrtho REPLACES that package; they never both run.

Each step's output is recorded, and for BoOrtho steps so is its change log (one
record per replacement or suggestion). Offsets in a log are relative to THAT
step's input, which is the previous step's output (the raw text for the first),
so a log can always be re-read against the stored stages. This is what feeds
reviewer decisions back into the right component (retrain byT5, refactor
BoOrtho).

The step list is configuration (``TISPELL_PIPELINE_STEPS``), not code: reorder,
drop or add a step without a deploy of new logic. Set ``TISPELL_PIPELINE=0`` to
bypass the whole pipeline and use the bare byT5 corrector.
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional

from . import boortho_steps, normalize, rules
from .corrector import Correction, Corrector, default_corrector

DEFAULT_STEPS = ["abbreviation", "variants", "byt5", "archaic", "particles"]
STEPS_ENV = "TISPELL_PIPELINE_STEPS"
ENABLED_ENV = "TISPELL_PIPELINE"
PIPELINE_VERSION = "norm-pipeline-v1"

BYT5_STEP = "byt5"
PARTICLES_STEP = "particles"
KNOWN_STEPS = set(normalize.NORMALIZE_STEPS) | {BYT5_STEP, PARTICLES_STEP}


def norm_changes(stage_outputs) -> List[Dict]:
    """The BoOrtho change records of a segment, flattened for the review screen.

    One dict per record: ``step``, ``replacement_type``, ``status``
    (``applied`` / ``suggested``), ``source``, ``target``, ``start``, ``end``
    (offsets into THAT step's input), ``entry``. Empty when the segment was not
    scored with BoOrtho (flag off, or scored before it existed).
    """
    out: List[Dict] = []
    for stage in (stage_outputs or {}).get("stages", []):
        for rec in stage.get("change_log", []):
            out.append({
                "step": stage["step"],
                "replacement_type": rec["replacement_type"],
                "status": rec["status"],
                "source": rec["source"],
                "target": rec["target"],
                "start": rec["start"],
                "end": rec["end"],
                "entry": rec["entry"],
            })
    return out


def steps_from_env() -> List[str]:
    raw = os.environ.get(STEPS_ENV, "").strip()
    if not raw:
        return list(DEFAULT_STEPS)
    return [s.strip() for s in raw.split(",") if s.strip()]


class PipelineCorrector:
    """Runs the configured steps over one segment.

    Implements the same ``Corrector`` seam as the bare model, so ``precompute``
    does not change. The returned dict carries extra ``stage_outputs`` (the
    audit trail) that ``precompute`` stores on the segment.
    """

    def __init__(self, byt5: Corrector, steps: Optional[List[str]] = None) -> None:
        self.byt5 = byt5
        self.steps = list(steps) if steps is not None else steps_from_env()
        unknown = [s for s in self.steps if s not in KNOWN_STEPS]
        if unknown:
            raise ValueError("unknown pipeline step(s): %s (known: %s)"
                             % (", ".join(unknown), ", ".join(sorted(KNOWN_STEPS))))
        if self.steps.count(BYT5_STEP) > 1:
            raise ValueError("the byt5 step may appear at most once")

    @property
    def max_parallel(self) -> int:
        """How many segments may be corrected at once.

        Only the hosted model is known to be safe to call from several threads.
        The BoOrtho steps (botok tokenizer, lexicon matcher) have not been
        checked for that, so with BoOrtho on everything runs one at a time.
        """
        if boortho_steps.enabled():
            return 1
        return max(1, int(getattr(self.byt5, "max_parallel", 1) or 1))

    @property
    def model_version(self) -> str:
        """Provenance stamp stored on every segment (DB column is String(100))."""
        inner = getattr(self.byt5, "model_version", "") or "no-model"
        tag = PIPELINE_VERSION
        if boortho_steps.enabled():
            tag += "+boortho" + (boortho_steps.version() or "")
        return ("%s|%s" % (tag, inner))[:100]

    def correct(self, text: str) -> Correction:
        newline = text.endswith("\n")
        body = text[:-1] if newline else text

        current = body
        byt5_input: Optional[str] = None
        confidence = None
        stages: List[Dict] = []
        for step in self.steps:
            before = current
            extra: Dict = {}
            if step == BYT5_STEP:
                byt5_input = before
                # The model only gets the words: leading/trailing whitespace (a
                # line break the sentence starts with) is layout, not spelling,
                # and the model drops it, which then showed as a change.
                core = before.strip()
                lead = before[:len(before) - len(before.lstrip())]
                trail = before[len(before.rstrip()):]
                result = self.byt5.correct(core) if core else {"corrected_text": "", "confidence": None}
                current = lead + result["corrected_text"].strip() + trail
                confidence = result.get("confidence")
            elif boortho_steps.enabled():
                # BoOrtho errors propagate on purpose: the document fails with
                # the message; we never skip a step or guess.
                current, change_log = boortho_steps.run_step(step, before)
                extra = {"change_log": change_log}
            elif step == PARTICLES_STEP:
                current = rules.fix_particles(before)
            else:
                current = normalize.normalize_step(before, step)
            stage = {"step": step, "output": current, "changed": current != before}
            stage.update(extra)
            stages.append(stage)

        if newline and not current.endswith("\n"):
            current += "\n"
        return {
            "corrected_text": current,
            "confidence": confidence,
            # The exact text byT5 saw (None when byt5 is not in the pipeline).
            # Training data must pair THIS with the human's final text.
            "stage_outputs": {
                "byt5_input": byt5_input,
                "stages": stages,
                "boortho_version": (boortho_steps.version()
                                    if boortho_steps.enabled() else None),
            },
        }


def default_pipeline_corrector() -> Corrector:
    """What the app uses when no corrector is injected."""
    base = default_corrector()
    if os.environ.get(ENABLED_ENV, "1").strip().lower() in ("0", "false", "no", "off"):
        return base
    return PipelineCorrector(base)
