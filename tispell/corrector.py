"""The corrector seam.

The weak spell-correction model is NOT loaded in-process. Everything that needs
a correction goes through the narrow :class:`Corrector` interface::

    correct(text: str) -> {"corrected_text": str, "confidence": float}

A later ticket provides the real implementation (a remote Modal call). In this
ticket, and in tests, the only implementation is :class:`FakeCorrector`, which
is fully deterministic and needs no GPU or network.

The app holds a single corrector instance (see :func:`tispell.app.create_app`),
so tests inject the fake simply by constructing the app with it.
"""
from __future__ import annotations

import hashlib
import os
import threading
from typing import Optional, Protocol, TypedDict, runtime_checkable


class _CorrectionBase(TypedDict):
    corrected_text: str
    confidence: float


class Correction(_CorrectionBase, total=False):
    # Audit trail from the review pipeline (see tispell.pipeline); absent when
    # the bare model is used.
    stage_outputs: dict


@runtime_checkable
class Corrector(Protocol):
    """Narrow seam: text in, corrected text + a [0, 1] confidence out.

    Implementations also carry a ``model_version`` string — the provenance
    stamp recorded on every segment/review the corrector produces.
    """

    model_version: str

    def correct(self, text: str) -> Correction:  # pragma: no cover - protocol
        ...


# The model identifier a corrector stamps onto segments/reviews for provenance.
FAKE_MODEL_VERSION = "fake-0"


class FakeCorrector:
    """A deterministic stand-in for the real model.

    * ``corrected_text`` is the input stripped of leading/trailing whitespace
      with internal runs of spaces collapsed — a cheap, stable transform that is
      occasionally a no-op and occasionally a real edit, which is enough to
      exercise the review flow in tests without any model.
    * ``confidence`` is derived from a hash of the input, so it is stable across
      runs and processes but varies per input across the whole [0, 1] range.
    """

    model_version = FAKE_MODEL_VERSION

    def correct(self, text: str) -> Correction:
        corrected = " ".join(text.split())
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        # Map the first two bytes to a stable value in [0, 1].
        confidence = ((digest[0] << 8) | digest[1]) / 65535.0
        return {"corrected_text": corrected, "confidence": round(confidence, 6)}


# Env that points the app at the remote (Modal-hosted) model.
MODAL_URL_ENV = "TISPELL_MODAL_URL"
MODAL_TOKEN_ENV = "TISPELL_MODAL_TOKEN"
MODAL_MODEL_VERSION_ENV = "TISPELL_MODEL_VERSION"
# How many sentences to send to Modal at once while scoring a document. Matches
# max_containers in modal_app.py: more than that would only queue on Modal.
MODAL_PARALLEL_ENV = "TISPELL_MODAL_PARALLEL"
DEFAULT_MODAL_PARALLEL = 3


def modal_parallel_from_env() -> int:
    try:
        return max(1, int(os.environ.get(MODAL_PARALLEL_ENV) or DEFAULT_MODAL_PARALLEL))
    except ValueError:
        return DEFAULT_MODAL_PARALLEL
# The model modal_app.py serves: the small Wylie byT5 (ONNX int8).
DEFAULT_MODAL_MODEL_VERSION = "bo-spell-checker-byt5s-wylie-v11-onnx-int8"


class ModalCorrector:
    """A thin HTTP client for the real model hosted on Modal (inference-only).

    It POSTs ``{"text": ...}`` to ``base_url`` and reads back
    ``{"corrected_text": ..., "confidence": ...}`` (``confidence`` may be null:
    the small byT5 does not give one). The server side is ``modal_app.py`` /
    ``tispell/model_service.py``. ``httpx`` is imported lazily so the module has
    no hard network dependency when only the fake is used.

    The timeout is long on purpose: the first call after the container has been
    idle waits for the model to load (about half a minute). A failed call raises;
    it is never swallowed or guessed.

    One HTTP client is kept open and reused, so each sentence does not pay for a
    new TLS handshake (that alone was ~40% of the time per sentence). The client
    is safe to share between threads, which is what lets ``precompute`` send
    ``max_parallel`` sentences at once: Modal runs up to ``max_containers``
    machines (see ``modal_app.py``), one sentence each.
    """

    def __init__(self, base_url: str, token: str = "",
                 model_version: str = DEFAULT_MODAL_MODEL_VERSION,
                 timeout: float = 120.0, max_parallel: Optional[int] = None,
                 transport=None) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.model_version = model_version
        self.timeout = timeout
        self.max_parallel = max_parallel if max_parallel is not None else modal_parallel_from_env()
        self._transport = transport  # tests pass an httpx.MockTransport
        self._client = None
        self._client_lock = threading.Lock()

    def _http(self):
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    import httpx
                    kwargs = {"transport": self._transport} if self._transport else {}
                    self._client = httpx.Client(timeout=self.timeout, **kwargs)
        return self._client

    def correct(self, text: str) -> Correction:
        headers = {"Authorization": "Bearer %s" % self.token} if self.token else {}
        resp = self._http().post(self.base_url, json={"text": text}, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
        confidence = payload.get("confidence")
        return {
            "corrected_text": payload["corrected_text"],
            "confidence": None if confidence is None else float(confidence),
        }


# Local TiSpell library (model + Hunspell + particles). Used when TISPELL_LOCAL=1.
LOCAL_ENV = "TISPELL_LOCAL"
LIBRARY_ENV = "TISPELL_LIBRARY"
WEIGHTS_ENV = "TISPELL_WEIGHTS"
DEFAULT_LIBRARY = ""  # set TISPELL_LIBRARY (see .env.example)
DEFAULT_WEIGHTS = ""  # set TISPELL_WEIGHTS (see .env.example)
LOCAL_MODEL_VERSION = "tibetan-byt5-v12b"


class LocalSpellCorrector:
    """The real TiSpell pipeline, running in this process.

    Loads the byT5 weights once, then for each sentence runs the same steps as
    the spell checker: the model, the Hunspell word check, and the particle
    fixer. The model is not loaded until the first sentence, so tests can
    construct this without torch.
    """

    model_version = LOCAL_MODEL_VERSION

    def __init__(self, library: str = "", weights: str = "") -> None:
        self.library = library or os.environ.get(LIBRARY_ENV) or DEFAULT_LIBRARY
        self.weights = weights or os.environ.get(WEIGHTS_ENV) or DEFAULT_WEIGHTS
        self._ready = False

    def _ensure_library(self) -> None:
        if self._ready:
            return
        import sys
        root = os.path.abspath(self.library)
        if root not in sys.path:
            sys.path.insert(0, root)
        import tibetan_spellcheck.model as model_mod
        if self.weights and os.path.isdir(self.weights):
            model_mod.MODEL_ID = self.weights
        self._ready = True

    def _correct_detailed(self, texts, **kwargs):
        self._ensure_library()
        import importlib
        correct_mod = importlib.import_module("tibetan_spellcheck.correct")
        from tibetan_spellcheck.guards import GuardSettings, PRESETS

        def review_word_check(preset, check_words):
            # Hunspell still drops a suggestion that is not a word. It does not
            # drop a real word the model wants to replace with another real word:
            # that is the edit a person is here to accept or keep.
            base = PRESETS[preset]
            if not check_words:
                return base
            if base is None:
                return GuardSettings(reject_valid_swap=False, require_valid_new=True)
            return GuardSettings(
                base.min_score, base.skip_edge_only, base.protect,
                False, True, base.max_change_ratio,
            )

        previous = correct_mod.with_word_check
        correct_mod.with_word_check = review_word_check
        try:
            return correct_mod.correct_detailed(texts, **kwargs)
        finally:
            correct_mod.with_word_check = previous

    def correct(self, text: str) -> Correction:
        newline = text.endswith("\n")
        body = text[:-1] if newline else text
        detail = self._correct_detailed(
            [body], check_words=True, fix_particles=True)[0]
        corrected = detail["corrected"]
        if newline and not corrected.endswith("\n"):
            corrected += "\n"
        return {"corrected_text": corrected, "confidence": None}


def default_corrector() -> Corrector:
    """The corrector the app uses when none is injected.

    ``TISPELL_LOCAL=1`` runs the TiSpell model and its post-processing on this
    machine. Otherwise ``TISPELL_MODAL_URL`` calls the hosted model. With
    neither set, the deterministic fake is used so tests need no weights.
    """
    if os.environ.get("TISPELL_ONNX_DIR", "").strip():
        # The small Wylie byT5 (ONNX int8). Lazy-loaded; see tispell/wylie_onnx.py.
        from .wylie_onnx import WylieOnnxCorrector
        return WylieOnnxCorrector()
    if os.environ.get(LOCAL_ENV, "").strip() in ("1", "true", "yes"):
        return LocalSpellCorrector()
    base_url = os.environ.get(MODAL_URL_ENV)
    if base_url:
        return ModalCorrector(
            base_url=base_url,
            token=os.environ.get(MODAL_TOKEN_ENV, ""),
            model_version=os.environ.get(
                MODAL_MODEL_VERSION_ENV, DEFAULT_MODAL_MODEL_VERSION),
        )
    return FakeCorrector()
