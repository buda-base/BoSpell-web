"""The review pipeline: normalise -> byT5 -> normalise -> particle fix.

::

    raw text
      -> abbreviation        (normalisation package, placeholder until installed)
      -> alt_spell           (normalisation package, placeholder)
      -> byt5                (the model: Modal / local; the ``Corrector`` seam)
      -> archaic             (normalisation package, placeholder)
      -> particles           (tibetan-particles; LAST, so it repairs any
                              particle the archaic step changed)

Each step's output is recorded, so we can show which step changed what and, in
the exports, feed reviewer decisions back into the right component (retrain
byT5, refactor the normalisation package).

The step list is configuration (``TISPELL_PIPELINE_STEPS``), not code: reorder,
drop or add a step without a deploy of new logic. Set ``TISPELL_PIPELINE=0`` to
bypass the whole pipeline and use the bare byT5 corrector.
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional

from . import normalize, rules
from .corrector import Correction, Corrector, default_corrector

DEFAULT_STEPS = ["abbreviation", "alt_spell", "byt5", "archaic", "particles"]
STEPS_ENV = "TISPELL_PIPELINE_STEPS"
ENABLED_ENV = "TISPELL_PIPELINE"
PIPELINE_VERSION = "norm-pipeline-v0"

BYT5_STEP = "byt5"
PARTICLES_STEP = "particles"
KNOWN_STEPS = set(normalize.NORMALIZE_STEPS) | {BYT5_STEP, PARTICLES_STEP}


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
        # DB column is String(100); keep the stamp short and readable.
        inner = getattr(byt5, "model_version", "") or "no-model"
        self.model_version = ("%s|%s" % (PIPELINE_VERSION, inner))[:100]

    def correct(self, text: str) -> Correction:
        newline = text.endswith("\n")
        body = text[:-1] if newline else text

        current = body
        byt5_input: Optional[str] = None
        confidence = None
        stages: List[Dict] = []
        for step in self.steps:
            before = current
            if step == BYT5_STEP:
                byt5_input = before
                result = self.byt5.correct(before)
                current = result["corrected_text"]
                confidence = result.get("confidence")
            elif step == PARTICLES_STEP:
                current = rules.fix_particles(before)
            else:
                current = normalize.normalize_step(before, step)
            stages.append({"step": step, "output": current,
                           "changed": current != before})

        if newline and not current.endswith("\n"):
            current += "\n"
        return {
            "corrected_text": current,
            "confidence": confidence,
            # The exact text byT5 saw (None when byt5 is not in the pipeline).
            # Training data must pair THIS with the human's final text.
            "stage_outputs": {"byt5_input": byt5_input, "stages": stages},
        }


def default_pipeline_corrector() -> Corrector:
    """What the app uses when no corrector is injected."""
    base = default_corrector()
    if os.environ.get(ENABLED_ENV, "1").strip().lower() in ("0", "false", "no", "off"):
        return base
    return PipelineCorrector(base)
