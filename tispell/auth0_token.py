"""Verify Auth0 API access tokens (JWT) with the tenant's JWKS.

This is the SPA-style seam used by the frontend's ``@auth0/auth0-react`` flow:
the browser obtains an Auth0 *access token* for our API audience and sends it as
``Authorization: Bearer <token>`` on every request. We validate that token here,
statelessly — no session cookie, no OAuth round-trip on the backend. The design
mirrors the sibling ``buddhistAI-cataloger`` service so both share one Auth0
tenant and one verification contract.

Verification needs two environment variables:

* ``AUTH0_DOMAIN``   — the tenant domain (e.g. ``my-tenant.us.auth0.com``).
* ``AUTH0_AUDIENCE`` — the API identifier the access token is issued for.

This module has no FastAPI dependency beyond raising ``HTTPException`` so the
HTTP layer in :mod:`tispell.app` can surface a clean 401/500.
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Optional

from fastapi import HTTPException


def _env(key: str) -> str:
    return (os.environ.get(key) or "").strip()


def api_enabled() -> bool:
    """True when both variables needed to verify an access token are set."""
    return bool(_env("AUTH0_DOMAIN") and _env("AUTH0_AUDIENCE"))


def _base_url(domain: str) -> str:
    domain = domain.rstrip("/")
    return domain if "://" in domain else "https://%s" % domain


@lru_cache(maxsize=1)
def _jwks_client():
    """A cached PyJWKClient for the tenant's signing keys (imported lazily so the
    dev/test path never requires PyJWT to be installed)."""
    from jwt import PyJWKClient  # local import: only needed in Auth0 mode

    domain = _env("AUTH0_DOMAIN")
    if not domain:
        raise RuntimeError("AUTH0_DOMAIN is not set")
    return PyJWKClient("%s/.well-known/jwks.json" % _base_url(domain))


def email_from_claims(payload: dict) -> str:
    """Email from the standard ``email`` claim, or a namespaced custom claim
    (``https://.../email``) added by an Auth0 Action. Lower-cased."""
    raw = payload.get("email")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()
    for key, val in payload.items():
        if (isinstance(key, str) and key.endswith("/email")
                and isinstance(val, str) and val.strip()):
            return val.strip().lower()
    return ""


def verify_access_token(token: str) -> dict:
    """Decode and validate an Auth0 access token for this API; return its claims.

    Raises ``HTTPException`` 500 if the server is mis-configured, or 401 if the
    token is missing, malformed, expired, or issued for the wrong audience.
    """
    import jwt  # local import: only needed in Auth0 mode

    domain = _env("AUTH0_DOMAIN")
    audience = _env("AUTH0_AUDIENCE")
    if not domain or not audience:
        raise HTTPException(
            status_code=500,
            detail="Server Auth0 configuration is incomplete "
                   "(AUTH0_DOMAIN, AUTH0_AUDIENCE)")

    issuer = _base_url(domain) + "/"
    try:
        signing_key = _jwks_client().get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=audience,
            issuer=issuer,
            leeway=60,
        )
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail="Invalid token") from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - any JWKS/network failure is a 401
        raise HTTPException(status_code=401,
                            detail="Could not verify token") from exc


def email_from_bearer(authorization: Optional[str]) -> str:
    """Email for a request's ``Authorization: Bearer <token>`` header, verified.

    Returns "" when the header is absent or not a bearer token (so the caller can
    fall through to another identity path); raises 401 when a bearer token is
    present but invalid.
    """
    if not authorization:
        return ""
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        return ""
    claims = verify_access_token(parts[1].strip())
    return email_from_claims(claims)
