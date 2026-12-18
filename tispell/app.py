"""The FastAPI application: the bootable walking skeleton.

Run it locally with::

    DATABASE_URL=postgresql://tispell:tispell@127.0.0.1:5433/tispell \
        uvicorn tispell.app:app --reload

``create_app`` is an application factory so tests can inject a disposable
session factory and the fake corrector. A process-wide ``app`` instance (bound
to the env-configured database and the default corrector) is exported for
uvicorn.

Endpoints in this ticket:
* ``GET /health``   — liveness + DB round-trip (no auth).
* ``GET /api/me``   — the current user and role, via the ``get_current_user``
  seam (Auth0 when configured, else a dev-login fallback user).
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from typing import Optional
from urllib.parse import urlencode

from fastapi import (BackgroundTasks, Depends, FastAPI, File, Form,
                     HTTPException, Request, UploadFile)
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from . import auth, auth0_token, rules
from .claims import (ClaimConflict, claim_document, pool, release_document)
from . import boortho_steps
from .corrector import Corrector
from .pipeline import default_pipeline_corrector, norm_changes
from .suggestions import resolve_suggestions
from .db.engine import health_check, make_sessionmaker, session_scope
from .db.models import Claim, Document, Review, Segment, User
from .ingest import MAX_DOCUMENT_BYTES, IngestError, ingest_document
from .precompute import (resume_unfinished, run_precompute, scored_segment_count, set_focus,
                         unfinished_document_ids)
from .reviews import (ReviewError, latest_review_for, review_as_dict,
                      submit_review)
from .export import (export_rows, recombined_text, export_training_corpus,
                     export_step_feedback, training_corpus_stats)

log = logging.getLogger("tispell.app")

# OAuth state saved at /login. The browser is supposed to bring the same state
# back in the session cookie, but on localhost that cookie often does not
# survive the hop out to Auth0 and back. The state value itself is unguessable,
# so a short-lived server copy is enough to finish the login.
_OAUTH_STATE_PREFIX = "_state_auth0_"
_oauth_states = {}


def _remember_oauth_state(session) -> None:
    now = time.time()
    for key in [k for k, value in _oauth_states.items()
                if not isinstance(value, dict) or value.get("exp", 0) < now]:
        _oauth_states.pop(key, None)
    for key, value in list(session.items()):
        if key.startswith(_OAUTH_STATE_PREFIX) and isinstance(value, dict):
            _oauth_states[key] = value


def _restore_oauth_state(session, state: str) -> None:
    if not state:
        return
    key = _OAUTH_STATE_PREFIX + state
    if session.get(key):
        return
    saved = _oauth_states.pop(key, None)
    if isinstance(saved, dict):
        session[key] = saved


def _jsonl_response(rows, filename: str) -> Response:
    """Serialise export rows as a downloadable JSONL (one JSON object per line)."""
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    if body:
        body += "\n"
    return Response(
        content=body,
        media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="%s"' % filename},
    )


# --------------------------------------------------------------------------
# The current-user seam
# --------------------------------------------------------------------------
def get_or_create_user(session: Session, email: str, role: str) -> User:
    """Upsert a user by email and keep their role in step with config."""
    user = session.execute(
        select(User).where(User.email == email)).scalar_one_or_none()
    if user is None:
        user = User(email=email, role=role)
        session.add(user)
        session.flush()
    elif user.role != role:
        user.role = role
        session.flush()
    return user


def get_current_user(session: Session, request: Request) -> User:
    """Identity seam for the platform.

    Identity is resolved in this order, and the user row is auto-provisioned on
    first sight (see :func:`get_or_create_user`), so there is no separate signup:

    1. **Auth0 access token** — an ``Authorization: Bearer <jwt>`` header, the
       SPA flow the frontend's ``@auth0/auth0-react`` uses. The token is verified
       statelessly against the tenant JWKS and the email is read from its claims.
       This is the primary path whenever ``AUTH0_DOMAIN``/``AUTH0_AUDIENCE`` are
       set, matching the sibling cataloger service.
    2. **Server session** — the email the legacy OAuth callback (``GET
       /callback``) stored in the signed session cookie. Kept as a fallback so an
       existing Regular-Web-App deployment still works.
    3. **Dev login** — when no Auth0 variables are set at all, the email from the
       ``X-Dev-User-Email`` header, then ``TISPELL_DEV_USER_EMAIL``, then
       ``dev@local``. This keeps local dev and the test suite tenant-free.

    The role is (re)derived from ``TISPELL_ADMIN_EMAILS`` on every call, so
    membership changes take effect without editing the DB.
    """
    email = ""
    if auth0_token.api_enabled():
        # Primary: a verified Bearer access token. A present-but-invalid token
        # raises 401 inside email_from_bearer; an absent one returns "".
        email = auth0_token.email_from_bearer(
            request.headers.get("Authorization"))

    if not email and auth.auth0_enabled():
        # Fallback: the legacy session-cookie identity.
        identity = request.scope.get("session") or {}
        email = (identity.get("user") or {}).get("email") if isinstance(
            identity.get("user"), dict) else identity.get("email")

    if not email and not (auth0_token.api_enabled() or auth.auth0_enabled()):
        # Dev-login fallback, only when no Auth0 configuration is present.
        email = auth.dev_user_email(request.headers.get(auth.DEV_USER_HEADER, ""))

    if not email:
        raise HTTPException(status_code=401, detail="Not signed in")

    role = auth.role_for_email(email)
    return get_or_create_user(session, email=email, role=role)


def _require_user(session: Session, request: Request) -> User:
    """The current authenticated user, or raise 401."""
    return get_current_user(session, request)


def _require_admin(session: Session, request: Request) -> User:
    """The current user, or raise 403 if they are not an admin."""
    user = _require_user(session, request)
    if user.role != auth.ROLE_ADMIN:
        raise HTTPException(status_code=403, detail="Admin access required")
    return user


# --------------------------------------------------------------------------
# App factory
# --------------------------------------------------------------------------
def create_app(session_factory: Optional[sessionmaker] = None,
               corrector: Optional[Corrector] = None) -> FastAPI:
    """Build the app.

    ``session_factory`` defaults to the lazily-created env-bound factory; pass a
    disposable one (e.g. bound to in-memory SQLite) in tests. ``corrector``
    defaults to the deterministic fake.
    """
    app = FastAPI(title="TiSpell v2", version="0.2.0")
    # A whole book of Tibetan JSON shrinks several times over when compressed.
    from starlette.middleware.gzip import GZipMiddleware
    app.add_middleware(GZipMiddleware, minimum_size=2048)
    app.state.session_factory = session_factory
    app.state.corrector = corrector or default_pipeline_corrector()

    def _model_of(c):
        """The byT5 model object inside a (possibly pipeline-wrapped) corrector."""
        return getattr(c, "byt5", c)

    app.state.boortho = {"enabled": boortho_steps.enabled(), "status": "off",
                         "error": None, "version": None}

    @app.on_event("startup")
    def _check_boortho() -> None:
        # Fail loudly at startup, not on the first upload (flag on only).
        if not boortho_steps.enabled():
            return
        state = app.state.boortho
        state["status"] = "loading"
        try:
            info = boortho_steps.check_ready()
            state.update(status="ready", version=info.get("version"))
            logging.getLogger("tispell.boortho").info(
                "BoOrtho ready (version %s).", state["version"])
        except Exception as exc:  # BoOrthoError or anything unexpected
            state.update(status="error", error=str(exc))
            logging.getLogger("tispell.boortho").error(
                "BoOrtho is enabled but NOT usable: %s", exc)

    @app.on_event("startup")
    def _warm_model() -> None:
        # Load a lazy model in the background so the first reviewer doesn't wait.
        model = _model_of(app.state.corrector)
        if (hasattr(model, "warmup")
                and os.environ.get("TISPELL_WARMUP", "1").strip() not in ("0", "false")):
            import threading

            def _go():
                try:
                    model.warmup()
                except Exception:  # status/error is recorded on the model
                    pass
            threading.Thread(target=_go, name="model-warmup", daemon=True).start()

    @app.on_event("startup")
    def _resume_unfinished_scoring() -> None:
        # Scoring runs inside this process, so a redeploy or restart mid-run
        # leaves documents stuck in "new"/"processing" with the review screen
        # waiting forever. Pick them up again. The lookup is one quick query; the
        # scoring itself runs in a background thread so startup is not delayed.
        if os.environ.get("TISPELL_RESUME_SCORING", "1").strip().lower() in ("0", "false", "no", "off"):
            return
        try:
            with session_scope(_factory()) as session:
                ids = unfinished_document_ids(session)
        except Exception:  # no tables yet, DB unreachable: never block startup
            logging.getLogger("tispell.precompute").exception(
                "could not look for unfinished documents")
            return
        if not ids:
            return
        import threading
        threading.Thread(
            target=resume_unfinished, args=(_factory(), app.state.corrector, ids),
            name="resume-scoring", daemon=True).start()

    # Auth0 (a Regular Web App, Authorization Code flow). Mounted ONLY when the
    # three AUTH0_* vars AND a session secret are set; otherwise the dev-login
    # fallback stands and none of the /login /callback /logout routes exist.
    if auth.auth0_enabled() and auth.session_secret():
        from starlette.middleware.sessions import SessionMiddleware
        from authlib.integrations.starlette_client import OAuth

        # A unique cookie name: on localhost, cookies are shared across ports/
        # apps, so a generic "session" name collides with other local dev servers
        # and breaks the OAuth state round-trip.
        app.add_middleware(
            SessionMiddleware,
            secret_key=auth.session_secret(),
            session_cookie="tispell_session",
            same_site="lax",
            https_only=False,
        )

        _cfg = auth.auth0_config()
        _domain = _cfg["domain"]
        _oauth = OAuth()
        _oauth.register(
            "auth0",
            client_id=_cfg["client_id"],
            client_secret=_cfg["client_secret"],
            # Explicit endpoints, so a login does not pay for an OIDC discovery
            # round-trip and the /login redirect can be built offline.
            access_token_url="https://%s/oauth/token" % _domain,
            authorize_url="https://%s/authorize" % _domain,
            userinfo_endpoint="https://%s/userinfo" % _domain,
            jwks_uri="https://%s/.well-known/jwks.json" % _domain,
            client_kwargs={"scope": "openid profile email"},
        )
        app.state.oauth = _oauth

        def _return_to(request: Request) -> str:
            """Absolute URL Auth0 sends the browser back to after logout."""
            return (os.environ.get("AUTH0_LOGOUT_RETURN_URL") or "").strip() \
                or str(request.base_url)

        @app.get("/login")
        async def login(request: Request):
            """Hand the browser to Auth0's Universal Login.

            ``?signup=1`` opens Auth0's sign-up tab instead of log-in, for the
            landing page's "Get started" (public registration is open)."""
            redirect_uri = _cfg["callback_url"] or str(request.url_for("callback"))
            extra = {}
            if request.query_params.get("signup"):
                extra["screen_hint"] = "signup"
            response = await _oauth.auth0.authorize_redirect(
                request, redirect_uri, **extra)
            _remember_oauth_state(request.session)
            return response

        @app.get("/callback")
        async def callback(request: Request):
            """Auth0 redirects here with a code; exchange it, record the email."""
            _restore_oauth_state(request.session, request.query_params.get("state"))
            try:
                token = await _oauth.auth0.authorize_access_token(request)
            except Exception as exc:  # noqa: BLE001 - surface any OAuth failure as 401
                log.warning("Auth0 callback failed: %s", exc)
                raise HTTPException(status_code=401,
                                    detail="Auth0 login failed.") from exc
            userinfo = token.get("userinfo")
            if not userinfo:
                userinfo = await _oauth.auth0.userinfo(token=token)
            email = ((userinfo or {}).get("email") or "").strip()
            if not email:
                raise HTTPException(status_code=401, detail="Auth0 returned no email")
            # get_current_user reads request.session["user"]["email"].
            request.session["user"] = {"email": email, "name": userinfo.get("name")}
            return RedirectResponse(url="/")

        @app.get("/logout")
        async def logout(request: Request):
            """Clear our session, then clear Auth0's and return to the app."""
            request.session.clear()
            params = urlencode({"client_id": _cfg["client_id"],
                                "returnTo": _return_to(request)})
            return RedirectResponse(url="https://%s/v2/logout?%s" % (_domain, params))

    def _factory() -> sessionmaker:
        factory = app.state.session_factory
        if factory is None:
            from .db.engine import get_sessionmaker
            factory = get_sessionmaker()
        return factory

    def get_db(request: Request):
        session = _factory()()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @app.get("/health")
    def health() -> dict:
        factory = app.state.session_factory
        engine = None
        if factory is not None:
            probe = factory()
            try:
                engine = probe.get_bind()
            finally:
                probe.close()
        body = {"status": "ok", "database": health_check(engine)}
        body["boortho"] = dict(app.state.boortho)
        model = _model_of(app.state.corrector)
        if hasattr(model, "status"):
            body["model"] = {"status": model.status,
                             "error": getattr(model, "error", None),
                             "load_seconds": getattr(model, "load_seconds", None)}
        return body

    @app.post("/api/rules/check")
    async def rules_check(request: Request) -> dict:
        """PUBLIC — the free rule-based normalizer. No login, no model, no DB:
        deterministic Unicode/tsheg/shad cleanup on the submitted text."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        text = ""
        if isinstance(body, dict):
            text = body.get("text") or ""
        if not isinstance(text, str):
            text = str(text)
        if len(text) > 20000:
            raise HTTPException(status_code=413, detail="Text too long (max 20k chars).")
        return rules.check_text(text)

    @app.post("/api/documents", status_code=201)
    async def upload_document(request: Request,
                              background_tasks: BackgroundTasks,
                              file: UploadFile = File(...),
                              title: str = Form(...),
                              session: Session = Depends(get_db)) -> dict:
        """Any signed-in user uploads a .txt/.json document of their own.

        Returns immediately with status ``new``; model pre-compute runs in a
        background task that fills each segment's suggestion and flips the
        document to ``ready``. Clients poll ``GET /api/documents/{id}/status``.
        The document is owned by the uploader and only they see it.
        """
        user = _require_user(session, request)
        data = await file.read()
        if len(data) > MAX_DOCUMENT_BYTES:
            raise HTTPException(status_code=413, detail="File is too large.")
        try:
            document = ingest_document(
                session, title=title, filename=file.filename or "",
                data=data, uploaded_by=user.id)
        except IngestError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        count = int(session.execute(
            select(func.count(Segment.id))
            .where(Segment.document_id == document.id)).scalar_one())
        document_id = document.id
        doc_title = document.title
        doc_status = document.status
        # Commit the document + segments NOW, before scheduling pre-compute. The
        # background task opens its OWN session and looks the document up by id;
        # committing here guarantees the row is visible when the task runs.
        # (Relying on the request's end-of-handler commit is racy: it can land
        # after the task has already started and the lookup fails — the
        # "document not found" race.)
        session.commit()
        background_tasks.add_task(
            run_precompute, _factory(), app.state.corrector, document_id)
        return {
            "id": document_id,
            "title": doc_title,
            "status": doc_status,
            "segment_count": count,
        }

    @app.get("/api/documents/{document_id}/status")
    def read_document_status(document_id: int, request: Request,
                             session: Session = Depends(get_db)) -> dict:
        """Lightweight poll endpoint: a document's pre-compute status + progress.

        Clients poll this after upload until ``status == "ready"`` (or
        ``"failed"``). ``scored`` / ``segment_count`` give coarse progress.
        """
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        segment_count = session.execute(
            select(func.count(Segment.id))
            .where(Segment.document_id == document_id)).scalar_one()
        return {
            "id": document.id,
            "title": document.title,
            "status": document.status,
            "status_detail": document.status_detail,
            "segment_count": int(segment_count),
            "scored": scored_segment_count(session, document_id),
        }

    @app.delete("/api/documents/{document_id}")
    def delete_document(document_id: int, request: Request,
                        session: Session = Depends(get_db)) -> dict:
        """Delete one of your own documents with its segments, reviews and claim."""
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        session.execute(delete(Claim).where(Claim.document_id == document_id))
        session.delete(document)
        return {"id": document_id, "deleted": True}

    @app.post("/api/documents/{document_id}/rescore")
    def rescore_document(document_id: int, request: Request,
                         background_tasks: BackgroundTasks,
                         session: Session = Depends(get_db)) -> dict:
        """Re-run pre-compute on your own document. Only unreviewed segments are
        refilled; already-reviewed segments keep their human-touched fields."""
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        background_tasks.add_task(
            run_precompute, _factory(), app.state.corrector, document.id)
        return {"id": document.id, "status": document.status, "rescoring": True}

    @app.get("/api/documents/{document_id}/segments")
    def read_segments(document_id: int, request: Request,
                      scored_after: Optional[str] = None,
                      session: Session = Depends(get_db)) -> dict:
        """Read a document's segments back, in order.

        With ``scored_after`` (the ``cursor`` of an earlier call) only the
        segments scored since then come back, so a screen watching a book being
        checked re-reads a few sentences, not the whole book, on every look.
        """
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        query = select(Segment).where(Segment.document_id == document_id)
        if scored_after:
            try:
                since = datetime.fromisoformat(scored_after)
            except ValueError:
                raise HTTPException(status_code=422, detail="Bad scored_after")
            # >= so a batch stored in the same instant is never missed; the
            # screen simply replaces a sentence it already has.
            query = query.where(Segment.scored_at >= since)
        segments = session.execute(query.order_by(Segment.index)).scalars().all()
        # One query for the caller's reviews of these segments (not one per
        # segment, which is thousands of queries for a book).
        latest = {}
        if segments:
            ids = [s.id for s in segments]
            for i in range(0, len(ids), 900):
                for r in session.execute(
                        select(Review)
                        .where(Review.segment_id.in_(ids[i:i + 900]),
                               Review.reviewer_id == user.id)
                        .order_by(Review.id)).scalars():
                    latest[r.segment_id] = r
        cursor = session.execute(
            select(func.max(Segment.scored_at))
            .where(Segment.document_id == document_id)).scalar()
        scored = scored_segment_count(session, document_id)
        total = session.execute(
            select(func.count(Segment.id))
            .where(Segment.document_id == document_id)).scalar()
        return {
            "document": {
                "id": document.id,
                "title": document.title,
                "status": document.status,
            },
            "total": total,
            "scored": scored,
            "cursor": cursor.isoformat() if cursor else None,
            "segments": [
                {
                    "id": s.id,
                    "index": s.index,
                    "char_start": s.char_start,
                    "char_end": s.char_start + len(s.original_text),
                    "original_text": s.original_text,
                    "tispell_output": s.tispell_output,
                    "confidence": s.confidence,
                    "model_version": s.model_version,
                    # BoOrtho's rule-based changes/suggestions, so the screen can
                    # colour them apart from the model's.
                    "norm_changes": norm_changes(s.stage_outputs),
                    # BoOrtho's "suggested" records, located in original_text,
                    # for the one-click buttons in the popup.
                    "suggestions": resolve_suggestions(s.original_text, s.stage_outputs),
                    # The caller's latest review of this segment, if any, so the
                    # review screen can resume where they left off.
                    "my_review": review_as_dict(latest.get(s.id)),
                }
                for s in segments
            ],
        }

    @app.post("/api/documents/{document_id}/focus")
    def focus_document(document_id: int, request: Request, body: dict,
                       session: Session = Depends(get_db)) -> dict:
        """Tell the checker where the reader is (a segment index), so the
        sentences there are checked next."""
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        try:
            index = int(body.get("index", 0))
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="index must be a number")
        set_focus(document.id, index)
        return {"id": document.id, "focus": index}

    @app.get("/api/pool")
    def read_pool(request: Request,
                  session: Session = Depends(get_db)) -> dict:
        """The self-serve pool: every document with claim state + progress.

        Any authenticated reviewer. Reading the pool lazily auto-releases any
        claims that have gone stale, so an abandoned document shows as
        available again.
        """
        user = _require_user(session, request)
        return {"documents": pool(session, user.id)}

    @app.post("/api/documents/{document_id}/claim")
    def claim(document_id: int, request: Request,
              session: Session = Depends(get_db)) -> dict:
        """Claim a whole document for the current reviewer.

        403-free for annotators — anyone signed in may claim from the pool.
        404 if the document does not exist, 409 if another reviewer holds it.
        Claiming a document you already hold refreshes it (idempotent).
        """
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        try:
            held = claim_document(session, document_id, user.id)
        except ClaimConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        return {
            "document_id": held.document_id,
            "holder": user.email,
            "claimed_by_me": True,
            "claimed_at": held.claimed_at.isoformat() if held.claimed_at else None,
            "last_active_at": (held.last_active_at.isoformat()
                               if held.last_active_at else None),
        }

    @app.post("/api/documents/{document_id}/release")
    def release(document_id: int, request: Request,
                session: Session = Depends(get_db)) -> dict:
        """Release a document the current reviewer holds, back to the pool.

        404 if the document does not exist or is not currently claimed, 403 if
        it is held by a different reviewer.
        """
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        try:
            release_document(session, document_id, user.id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        return {"document_id": document_id, "released": True}

    @app.post("/api/segments/{segment_id}/review", status_code=201)
    async def review_segment(segment_id: int, request: Request,
                             session: Session = Depends(get_db)) -> dict:
        """Record one review action on a segment (append-only).

        Body: ``{"action": "accept"|"edit"|"keep"|"flag", "final_text"?,
        "flag_reason"?}``. Owner-only (the segment's document must belong to the
        caller). Every call inserts a new ``reviews`` row; a segment can be
        re-reviewed, which appends another row rather than overwriting.
        """
        user = _require_user(session, request)
        segment = session.get(Segment, segment_id)
        if segment is None:
            raise HTTPException(status_code=404, detail="Segment not found")
        document = session.get(Document, segment.document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Segment not found")

        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - any malformed/empty body is a 422 below
            body = {}
        if not isinstance(body, dict):
            body = {}

        # Keep the reviewer's claim fresh (idempotent for the owner); this also
        # bumps last_active_at so the document isn't swept mid-review.
        try:
            claim_document(session, document.id, user.id)
        except ClaimConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc))

        try:
            review = submit_review(
                session, segment, user.id,
                action=body.get("action"),
                final_text=body.get("final_text"),
                flag_reason=body.get("flag_reason"),
                provenance=body.get("provenance"),
                suggestion_feedback=body.get("suggestion_feedback"))
        except ReviewError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

        # First review moves a ready document into review; never go backwards.
        if document.status == "ready":
            document.status = "in_progress"
        return review_as_dict(review)

    @app.delete("/api/segments/{segment_id}/review")
    def clear_segment_review(segment_id: int, request: Request,
                             session: Session = Depends(get_db)) -> dict:
        """Forget your reviews of one sentence (used by Undo)."""
        user = _require_user(session, request)
        segment = session.get(Segment, segment_id)
        document = session.get(Document, segment.document_id) if segment else None
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Segment not found")
        session.execute(delete(Review).where(
            Review.segment_id == segment_id, Review.reviewer_id == user.id))
        return {"segment_id": segment_id, "cleared": True}

    @app.post("/api/documents/{document_id}/reset")
    def reset_document(document_id: int, request: Request,
                       session: Session = Depends(get_db)) -> dict:
        """Start over: remove every review of your document and its claim."""
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        segment_ids = select(Segment.id).where(Segment.document_id == document_id)
        session.execute(delete(Review).where(Review.segment_id.in_(segment_ids)))
        session.execute(delete(Claim).where(Claim.document_id == document_id))
        if document.status in ("in_progress", "done"):
            document.status = "ready"
        return {"id": document_id, "reset": True}

    @app.get("/api/documents/{document_id}/recombined")
    def recombined(document_id: int, request: Request,
                   session: Session = Depends(get_db)) -> dict:
        """The document rebuilt from its reviewed segments' golden text.

        Owner-only. Each segment contributes its latest review's ``final_text``
        (or the original where not yet reviewed), joined in index order.
        """
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        return {
            "document_id": document.id,
            "title": document.title,
            "text": recombined_text(session, document.id, user.id),
        }

    @app.get("/api/documents/{document_id}/export.jsonl")
    def export_document(document_id: int, request: Request,
                        session: Session = Depends(get_db)) -> Response:
        """Download this document's reviewed segments as JSONL (owner-only).

        One line per reviewed segment; kept-original rows are included and
        flagged segments excluded.
        """
        user = _require_user(session, request)
        document = session.get(Document, document_id)
        if document is None or document.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Document not found")
        rows = export_rows(session, [document.id], user.id)
        return _jsonl_response(rows, "document-%d.jsonl" % document.id)

    @app.get("/api/export.jsonl")
    def export_all(request: Request,
                   session: Session = Depends(get_db)) -> Response:
        """Download ALL of the caller's reviewed segments as one JSONL corpus."""
        user = _require_user(session, request)
        doc_ids = list(session.execute(
            select(Document.id).where(Document.uploaded_by == user.id)
        ).scalars().all())
        rows = export_rows(session, doc_ids, user.id)
        return _jsonl_response(rows, "tispell-export.jsonl")

    @app.get("/api/admin/stats")
    def admin_stats(request: Request,
                    session: Session = Depends(get_db)) -> dict:
        """Headline counts for the admin dashboard (admin-only)."""
        _require_admin(session, request)
        return training_corpus_stats(session)

    @app.get("/api/admin/export.jsonl")
    def admin_export(request: Request,
                     session: Session = Depends(get_db)) -> Response:
        """Download the full byT5 training corpus — every annotator's reviews
        across every document, as one JSONL file (admin-only)."""
        _require_admin(session, request)
        rows = export_training_corpus(session)
        return _jsonl_response(rows, "tispell-training-corpus.jsonl")

    @app.get("/api/admin/step-feedback.jsonl")
    def admin_step_feedback(request: Request,
                            session: Session = Depends(get_db)) -> Response:
        """Per-pipeline-step reviewer feedback — what each normalisation / particle
        step changed and whether the reviewers' final text kept it. Used to
        refactor the normalisation package (admin-only)."""
        _require_admin(session, request)
        rows = export_step_feedback(session)
        return _jsonl_response(rows, "tispell-step-feedback.jsonl")

    @app.get("/api/me")
    def me(request: Request, session: Session = Depends(get_db)) -> dict:
        user = get_current_user(session, request)
        return {
            "id": user.id,
            "email": user.email,
            "role": user.role,
            "is_admin": user.role == auth.ROLE_ADMIN,
            "reliability_score": user.reliability_score,
            "auth0_enabled": auth0_token.api_enabled() or auth.auth0_enabled(),
        }

    return app


# Exported for ``uvicorn tispell.app:app`` in prod/dev.
app = create_app()
