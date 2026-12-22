"""The model as a small web service: text in, corrected text out.

This is what runs inside the Modal container (see ``modal_app.py``), but it is
plain FastAPI around any ``Corrector``, so it can be run and tested anywhere
without Modal::

    POST /          {"text": "..."}  ->  {"corrected_text": "...",
                                          "confidence": null,
                                          "model_version": "..."}
    POST /score     {"texts": [...]} ->  {"scores": [float | null, ...],
                                          "model": "...", "model_version": "..."}
    GET  /health                     ->  {"status": "ok", "model": "...", ...}   (no key needed)

``/score`` gives, per text, the log10 probability that the model leaves it
unchanged (BoCritic's fluency weigher calls it); ``null`` = the model cannot
read that text.

The request/response shape is exactly what ``ModalCorrector`` in
``tispell/corrector.py`` sends and reads, so the review tool needs only
``TISPELL_MODAL_URL`` and ``TISPELL_MODAL_TOKEN`` to use it.

Security: every POST needs ``Authorization: Bearer <token>``. The service fails
closed: with no token configured it refuses to start rather than serve anyone.
"""
from __future__ import annotations

import hmac
import logging
from typing import List, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel

from .corrector import Corrector

log = logging.getLogger("tispell.model_service")

# The review tool sends one segment (at most ~300 characters). Allow generous
# headroom but refuse anything that would tie a container up for minutes.
MAX_TEXT_CHARS = 5000
# Texts per /score request (BoCritic sends at most 256).
MAX_SCORE_TEXTS = 512


class CorrectRequest(BaseModel):
    text: str


class ScoreRequest(BaseModel):
    texts: List[str]


def create_service(corrector: Corrector, token: str) -> FastAPI:
    if not token or not token.strip():
        raise RuntimeError(
            "No API token configured. Refusing to start an unauthenticated model service.")
    expected = token.strip().encode("utf-8")

    app = FastAPI(title="TiSpell model service", docs_url=None, redoc_url=None)

    def require_token(request: Request) -> None:
        header = request.headers.get("authorization", "")
        scheme, _, given = header.partition(" ")
        ok = scheme.lower() == "bearer" and hmac.compare_digest(
            given.strip().encode("utf-8"), expected)
        if not ok:
            raise HTTPException(status_code=401, detail="Missing or wrong API token.",
                                headers={"WWW-Authenticate": "Bearer"})

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "model_version": getattr(corrector, "model_version", ""),
            # BoCritic stamps its results with this name.
            "model": getattr(corrector, "model_version", ""),
            "model_status": getattr(corrector, "status", "unknown"),
        }

    @app.post("/", dependencies=[Depends(require_token)])
    def correct(body: CorrectRequest) -> dict:
        if len(body.text) > MAX_TEXT_CHARS:
            raise HTTPException(
                status_code=413,
                detail="Text is %d characters; the limit is %d." % (len(body.text), MAX_TEXT_CHARS))
        try:
            result = corrector.correct(body.text)
        except Exception as exc:  # noqa: BLE001 - report, never guess
            log.exception("Model call failed")
            raise HTTPException(status_code=500, detail="Model error: %s" % exc) from exc
        confidence: Optional[float] = result.get("confidence")
        return {
            "corrected_text": result["corrected_text"],
            "confidence": confidence,
            "model_version": getattr(corrector, "model_version", ""),
        }

    @app.post("/score", dependencies=[Depends(require_token)])
    def score(body: ScoreRequest) -> dict:
        if not hasattr(corrector, "score"):
            raise HTTPException(status_code=501, detail="This model does not give scores.")
        if len(body.texts) > MAX_SCORE_TEXTS:
            raise HTTPException(
                status_code=413,
                detail="%d texts; the limit is %d per request." % (len(body.texts), MAX_SCORE_TEXTS))
        if any(len(t) > MAX_TEXT_CHARS for t in body.texts):
            raise HTTPException(
                status_code=413, detail="A text is over %d characters." % MAX_TEXT_CHARS)
        try:
            scores = corrector.score(body.texts)
        except Exception as exc:  # noqa: BLE001 - report, never guess
            log.exception("Model scoring failed")
            raise HTTPException(status_code=500, detail="Model error: %s" % exc) from exc
        version = getattr(corrector, "model_version", "")
        return {"scores": scores, "model": version, "model_version": version}

    return app
