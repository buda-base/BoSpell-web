"""The small, fast byT5 spell-checker (Wylie, ONNX int8) as a ``Corrector``.

Model: ``BDRC/Bo-Spell-Checker`` (private on Hugging Face), the ``onnx-int8``
folder. It was trained on Wylie (EWTS), not Tibetan script, so every chunk is
converted to Wylie, corrected, and converted back. The logic mirrors
``scripts/optimized/predict_ct2.py`` in the model repo so results match its eval:

* the text is cut after every shad (།) and each piece is corrected on its own;
* the trailing tsheg/shad/space of a piece is cut off before the model and put
  back afterwards, so the model never has to learn endings;
* a piece whose Wylie round trip does not give the original back is copied
  through unchanged (the conversion, not the model, would have rewritten it).

Loading is **lazy and thread-safe**: nothing heavy is imported or read until the
first ``correct()`` (or ``warmup()``). Progress is logged, and ``status`` is
``"idle" | "loading" | "ready" | "error"`` so the app can show it.

Needs (not in requirements-webapp.txt on purpose — only this corrector uses them)::

    optimum[onnxruntime]  transformers==4.48.*  torch  pyewts

Configure with ``TISPELL_ONNX_DIR`` (path to the ``onnx-int8`` folder).
"""
from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
from typing import List, Optional

from .corrector import Correction

log = logging.getLogger("tispell.model")

ONNX_DIR_ENV = "TISPELL_ONNX_DIR"
# How many CPU threads the model may use. Unset = onnxruntime's default (one
# per core it can see). In a container that sees the host's many cores but is
# only given a few, that default oversubscribes and runs slower, so the Modal
# image sets this to the cores it pays for.
ONNX_THREADS_ENV = "TISPELL_ONNX_THREADS"
ONNX_MODEL_VERSION = "bo-spell-checker-byt5s-wylie-v11-onnx-int8"

# Cut after every shad, and at every line break; keep the shad and the line
# break with their piece. Line breaks must never reach the model: the Wylie
# round trip would turn one into a tsheg and silently join two lines.
CHUNKS = re.compile(r"[^།\r\n]*།+[\r\n]*|[^།\r\n]*[\r\n]+|[^།\r\n]+")
TRAIL = "་། \t\r\n"      # what is hidden from the model and restored afterwards

BEAM = 3
MAX_LEN_FACTOR = 1.6
# Wylie uses a space for the tsheg: do not penalise repeating it.
REPETITION_PENALTY = 1.0
BATCH_SIZE = 16
# Scoring: the model was trained on pieces of at most 380 Wylie bytes.
MAX_SCORE_WYLIE_BYTES = 380


def split_edge(text: str):
    core = text.rstrip(TRAIL)
    return core, text[len(core):]


class WylieOnnxCorrector:
    model_version = ONNX_MODEL_VERSION

    def __init__(self, model_dir: str = "") -> None:
        self.model_dir = model_dir or os.environ.get(ONNX_DIR_ENV, "")
        self.status = "idle"
        self.error: Optional[str] = None
        self.load_seconds: Optional[float] = None
        self._lock = threading.Lock()
        self._model = None
        self._tok = None
        self._to_wy = None
        self._to_bo = None

    # ---- loading ---------------------------------------------------------
    def warmup(self) -> None:
        """Load now (idempotent). Safe to call from a background thread."""
        self._ensure_loaded()

    def _ensure_loaded(self) -> None:
        if self.status == "ready":
            return
        with self._lock:
            if self.status == "ready":
                return
            if not self.model_dir or not os.path.isdir(self.model_dir):
                self.status, self.error = "error", (
                    "model folder not found: %r (set %s)" % (self.model_dir, ONNX_DIR_ENV))
                raise RuntimeError(self.error)
            self.status = "loading"
            log.info("Loading byT5 model from %s ...", self.model_dir)
            t0 = time.time()
            try:
                import pyewts
                from optimum.onnxruntime import ORTModelForSeq2SeqLM
                from transformers import AutoTokenizer

                conv = pyewts.pyewts()
                self._to_wy, self._to_bo = conv.toWylie, conv.toUnicode
                self._tok = AutoTokenizer.from_pretrained(self.model_dir)
                kwargs = {}
                threads = int(os.environ.get(ONNX_THREADS_ENV) or 0)
                if threads > 0:
                    import onnxruntime as ort
                    opts = ort.SessionOptions()
                    opts.intra_op_num_threads = threads
                    opts.inter_op_num_threads = 1
                    kwargs["session_options"] = opts
                self._model = ORTModelForSeq2SeqLM.from_pretrained(
                    self.model_dir, provider="CPUExecutionProvider", **kwargs)
                # optimum sizes the empty key/value cache as d_model // heads;
                # byT5-small here uses d_kv = 64 (same fix as predict_ct2.py).
                self._model.decoder.embed_size_per_head = self._model.config.d_kv
            except Exception as exc:  # noqa: BLE001 - surfaced via status
                self.status, self.error = "error", "%s: %s" % (type(exc).__name__, exc)
                log.error("Model failed to load: %s", self.error)
                raise
            self.load_seconds = round(time.time() - t0, 1)
            self.status = "ready"
            log.info("Model ready (loaded in %.1fs).", self.load_seconds)

    # ---- the model call (overridable in tests) ---------------------------
    def _generate(self, wylie_chunks: List[str]) -> List[str]:
        import torch
        order = sorted(range(len(wylie_chunks)), key=lambda i: len(wylie_chunks[i]))
        out: List[Optional[str]] = [None] * len(wylie_chunks)
        for k in range(0, len(order), BATCH_SIZE):
            idx = order[k:k + BATCH_SIZE]
            enc = self._tok([wylie_chunks[i] for i in idx],
                            return_tensors="pt", padding=True)
            longest = enc["input_ids"].shape[1]
            with torch.no_grad():
                gen = self._model.generate(
                    **enc, num_beams=BEAM, repetition_penalty=REPETITION_PENALTY,
                    max_new_tokens=int(longest * MAX_LEN_FACTOR))
            for i, ids in zip(idx, gen):
                out[i] = self._tok.decode(ids, skip_special_tokens=True)
        return out  # type: ignore[return-value]

    def _copy_logprob(self, wylie_texts: List[str]) -> List[float]:
        """log10 probability that the model writes each text back unchanged.

        One teacher-forced pass (no search): the text is both the input and the
        target, and the per-byte log-probabilities (plus the end token) are
        summed (the quantity BoCritic's ByT5 weigher uses).
        """
        import torch
        start = self._model.config.decoder_start_token_id
        out: List[float] = []
        # One text per call: this ONNX export gives wrong log-probabilities when
        # several texts share a batch (checked: scores change with the batch).
        for wylie in wylie_texts:
            labels = self._tok([wylie], return_tensors="pt")["input_ids"]
            decoder_in = torch.cat([torch.full_like(labels[:, :1], start), labels[:, :-1]], dim=1)
            with torch.no_grad():
                logits = self._model(input_ids=labels, attention_mask=torch.ones_like(labels),
                                     decoder_input_ids=decoder_in).logits
            logp = torch.log_softmax(logits.float(), dim=-1)
            out.append(float(logp.gather(-1, labels.unsqueeze(-1)).sum()) / math.log(10))
        return out

    # ---- scoring ---------------------------------------------------------
    def _score_wylie(self, text: str) -> Optional[str]:
        """The Wylie the model scores, or None if it cannot read the text."""
        core = text.strip(TRAIL)
        if not core:
            return None                                  # only marks or space
        wylie = self._to_wy(core)
        if len(wylie.encode("utf-8")) > MAX_SCORE_WYLIE_BYTES:
            return None                                  # longer than it was trained on
        if self._to_bo(wylie) != core:
            return None                                  # round trip not exact
        return wylie

    def score(self, texts: List[str]) -> List[Optional[float]]:
        """For each text, the log10 probability the model leaves it unchanged
        (higher = more fluent), or None when it cannot read it. Marks at either
        end are set aside first, as BoCritic's ``ByT5Scorer`` does."""
        self._ensure_loaded()
        wylie = [self._score_wylie(t) for t in texts]
        readable = [w for w in wylie if w is not None]
        scores = iter(self._copy_logprob(readable) if readable else [])
        return [None if w is None else next(scores) for w in wylie]

    # ---- the Corrector seam ----------------------------------------------
    def correct(self, text: str) -> Correction:
        self._ensure_loaded()
        return {"corrected_text": self._correct_text(text), "confidence": None}

    def _correct_text(self, text: str) -> str:
        pieces, todo = [], []
        for chunk in CHUNKS.findall(text):
            core, tail = split_edge(chunk)
            if not core.strip():
                pieces.append((None, chunk))            # only punctuation/space
                continue
            wylie = self._to_wy(core)
            if self._to_bo(wylie) != core:               # round trip not exact
                pieces.append((None, chunk))             # copy through unchanged
                continue
            pieces.append((len(todo), tail))
            todo.append(wylie)

        fixed = self._generate(todo) if todo else []
        out = []
        for ref, tail in pieces:
            if ref is None:
                out.append(tail)
            else:
                out.append(self._to_bo(fixed[ref]).rstrip(TRAIL) + tail)
        return "".join(out)
