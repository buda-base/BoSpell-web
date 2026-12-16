"""Seam for the organisation's text-normalisation package (PLACEHOLDER).

The real package is being written separately. Until it is installed, every
step here is a no-op passthrough, so the pipeline runs end to end today and the
real package can be dropped in without touching any caller.

Expected contract of the real package (agreed shape)::

    normalize(text: str, steps: list[str] | None = None) -> str

``steps`` names the normalisation steps to run, in order. Steps used by the
review pipeline (see :mod:`tispell.pipeline`):

* ``abbreviation`` — expand abbreviations            (BEFORE byT5)
* ``alt_spell``    — alternate spelling -> standard  (BEFORE byT5)
* ``archaic``      — archaic forms -> modern         (AFTER byT5)

Wiring it up later:

1. Add the package to ``requirements-webapp.txt`` (a commented placeholder line
   is already there).
2. Set ``TISPELL_NORMALIZER_MODULE`` to its import name if it is not
   ``tibetan_normalizer``.

If the module is missing, or does not expose ``normalize``, each step is a
passthrough. A real error raised by the package is NOT swallowed.
"""
from __future__ import annotations

import importlib
import os
from typing import Callable, List, Optional, TypedDict

MODULE_ENV = "TISPELL_NORMALIZER_MODULE"
DEFAULT_MODULE = "tibetan_normalizer"

# Normalisation steps this seam knows about (byT5 and particles are handled by
# the pipeline itself, not by this package).
NORMALIZE_STEPS = ("abbreviation", "alt_spell", "archaic")

_impl: Optional[Callable[..., str]] = None
_impl_loaded = False


class StepResult(TypedDict):
    step: str
    output: str
    changed: bool


def _load() -> Optional[Callable[..., str]]:
    """The real ``normalize`` function, or ``None`` while it is a placeholder."""
    global _impl, _impl_loaded
    if _impl_loaded:
        return _impl
    _impl_loaded = True
    name = os.environ.get(MODULE_ENV, DEFAULT_MODULE).strip()
    if not name:
        return None
    try:
        mod = importlib.import_module(name)
    except ImportError:
        return None
    fn = getattr(mod, "normalize", None)
    _impl = fn if callable(fn) else None
    return _impl


def reset_cache() -> None:
    """Forget the loaded package (tests; or after changing the env)."""
    global _impl, _impl_loaded
    _impl, _impl_loaded = None, False


def is_installed() -> bool:
    """True once the real normalisation package is importable."""
    return _load() is not None


def normalize_step(text: str, step: str) -> str:
    """Run ONE normalisation step. Passthrough while the package is absent."""
    if step not in NORMALIZE_STEPS:
        raise ValueError("unknown normalisation step %r (known: %s)"
                         % (step, ", ".join(NORMALIZE_STEPS)))
    fn = _load()
    if fn is None:
        return text
    return fn(text, steps=[step])


def normalize(text: str, steps: Optional[List[str]] = None) -> str:
    """Run the named normalisation steps in order (default: all of them)."""
    for step in (steps if steps is not None else NORMALIZE_STEPS):
        text = normalize_step(text, step)
    return text


def normalize_audit(text: str,
                    steps: Optional[List[str]] = None) -> List[StepResult]:
    """Like :func:`normalize` but keeps every step's output (for the audit log)."""
    results: List[StepResult] = []
    for step in (steps if steps is not None else NORMALIZE_STEPS):
        out = normalize_step(text, step)
        results.append({"step": step, "output": out, "changed": out != text})
        text = out
    return results
