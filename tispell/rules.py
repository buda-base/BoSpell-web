"""Rule-based Tibetan cleanup for the *free* checker.

Two deterministic, model-free passes:

1. **Normalization** — pure Unicode + regex (NFC, whitespace, tsheg and shad
   spacing). Mirrors ``scripts/prepare_tispell_data/tibetan_normalize.py`` so the
   free tool matches the training-corpus preprocessing.
2. **Particle correction** — the organisation's own ``tibetan_particles`` package
   (genitive/agentive/quote/… particle rules). We do NOT vendor a copy: the
   package is imported and run in-process from wherever it lives on the machine
   (``TISPELL_PARTICLES_SRC``, else the monorepo default). If it can't be loaded
   the checker degrades gracefully to normalization only, so the public endpoint
   never breaks.

Both passes are deterministic and touch no private data, so the endpoint is
served without authentication. The byT5 spell-corrector stays behind login.
"""
from __future__ import annotations

import os
import re
import sys
import unicodedata

SHAD_RE = re.compile(r"[།༎༏༐༑]")
WHITESPACE_RE = re.compile(r"\s+")
DOUBLE_TSHEG_RE = re.compile(r"[་༌]{2,}")
TSHEG_BEFORE_SHAD_RE = re.compile(r"[་༌]+([།༎༏༐༑])")
SPACE_BEFORE_SHAD_RE = re.compile(r"\s+([།༎༏༐༑])")
SPACE_AFTER_TSHEG_RE = re.compile(r"([་༌])\s+")
# A space between two Tibetan letters stands in for a tsheg; canonicalize it.
# Tsheg (0F0B–0F0C) and shad marks (0F0D–0F11) are excluded from either side.
SPACE_BETWEEN_TIBETAN_RE = re.compile(
    r"([ༀ-༊༒-࿿])\s+([ༀ-༊༒-࿿])"
)


def normalize_text(text: str) -> str:
    """Return ``text`` with the rule-based cleanup applied.

    Empty / whitespace-only input yields an empty string. Unlike the data-prep
    helper this never returns ``None`` — a web form always gets a string back.
    """
    if not isinstance(text, str):
        text = str(text or "")
    text = unicodedata.normalize("NFC", text)
    # CHE MGO ༸ (U+0F38) → digit-seven form ༧ (U+0F27); paluta ྅ → ༣.
    text = text.replace("༸", "༧").replace("྅", "༣")
    text = WHITESPACE_RE.sub(" ", text).strip()
    text = SPACE_BEFORE_SHAD_RE.sub(r"\1", text)      # ཐུག ། → ཐུག།
    text = SPACE_AFTER_TSHEG_RE.sub(r"\1", text)      # ནི་ གཉེན → ནི་གཉེན
    prev = None
    while prev != text:                               # འདིའི ལུང → འདིའི་ལུང
        prev = text
        text = SPACE_BETWEEN_TIBETAN_RE.sub(r"\1་\2", text)
    text = DOUBLE_TSHEG_RE.sub("་", text)             # ཀ་་ཁ → ཀ་ཁ
    text = TSHEG_BEFORE_SHAD_RE.sub(r"\1", text)      # ཀ་། → ཀ།
    return text.strip()


# --- particle correction (the org's tibetan_particles package, run in-process) --

# Where to find the package if it isn't already importable. Mirrors the
# machine-local default in corrector.py; override with TISPELL_PARTICLES_SRC.
_DEFAULT_PARTICLES_SRC = ""  # set TISPELL_PARTICLES_SRC (see .env.example)
_particles_mod = None
_particles_loaded = False


def _load_particles():
    """Import ``tibetan_particles`` once, adding its src to sys.path if needed.

    Returns the module, or ``None`` if the package can't be found or is turned
    off (``TISPELL_PARTICLES=0``). Never raises.
    """
    global _particles_mod, _particles_loaded
    if _particles_loaded:
        return _particles_mod
    _particles_loaded = True
    if os.environ.get("TISPELL_PARTICLES", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    try:
        import tibetan_particles as mod  # already installed / on path
    except Exception:
        src = os.environ.get("TISPELL_PARTICLES_SRC", _DEFAULT_PARTICLES_SRC)
        if src and os.path.isdir(src) and src not in sys.path:
            sys.path.insert(0, src)
        try:
            import tibetan_particles as mod
        except Exception:
            mod = None
    _particles_mod = mod
    return mod


def fix_particles(text: str) -> str:
    """Correct Tibetan particles with the org package (all default groups).

    Uses the package's auto backend (botok when available). Any failure — the
    package missing, botok unavailable, a bad input — returns ``text`` unchanged
    so the free endpoint always responds.
    """
    if not text or not text.strip():
        return text
    mod = _load_particles()
    if mod is None:
        return text
    try:
        return mod.fix_particles(text)
    except Exception:
        return text


def check_text(text: str) -> dict:
    """Clean ``text`` (normalize, then fix particles) and report if it changed."""
    cleaned = fix_particles(normalize_text(text))
    return {
        "original": text,
        "normalized": cleaned,
        "changed": cleaned != (text or ""),
    }
