"""Placeholder normalisation steps (used only when ``TISPELL_BOORTHO`` is off).

With the flag on, the real work is done by BoOrtho (see
:mod:`tispell.boortho_steps`). With it off, these steps are plain passthroughs so
the pipeline keeps its shape and behaves exactly as it did before BoOrtho.
"""
from __future__ import annotations

# Steps BoOrtho provides. byT5 and particles are handled by the pipeline itself.
NORMALIZE_STEPS = ("abbreviation", "variants", "archaic")


def normalize_step(text: str, step: str) -> str:
    """Passthrough. Raises for an unknown step name."""
    if step not in NORMALIZE_STEPS:
        raise ValueError("unknown normalisation step %r (known: %s)"
                         % (step, ", ".join(NORMALIZE_STEPS)))
    return text
