"""Auth configuration and role helpers.

Auth is server-side. Auth0 (a Regular Web Application) is active ONLY when all
three of ``AUTH0_DOMAIN`` / ``AUTH0_CLIENT_ID`` / ``AUTH0_CLIENT_SECRET`` are
set (:func:`auth0_enabled`). When they are not, the app falls back to a simple
dev-login seam so local dev and the test suite work without a tenant.

Admin-ness is derived from the ``TISPELL_ADMIN_EMAILS`` allow-list in BOTH
modes, so the role of a user follows config without touching the database by
hand. All configuration is read from the environment only — nothing is
hard-coded.

This module intentionally has no FastAPI / web dependency; the HTTP wiring lives
in :mod:`tispell.app` and reads identity through these helpers.
"""
from __future__ import annotations

import os
from typing import Dict, Set

# Every one of these must be set for Auth0 to switch on.
AUTH0_REQUIRED = ("AUTH0_DOMAIN", "AUTH0_CLIENT_ID", "AUTH0_CLIENT_SECRET")

# Role values stored on ``users.role`` (see tispell.db.models).
ROLE_ADMIN = "admin"
ROLE_ANNOTATOR = "annotator"

# Dev-login fallback: which email the current user is when Auth0 is off. Tests
# and local dev can override per-request with the ``X-Dev-User-Email`` header,
# or process-wide with ``TISPELL_DEV_USER_EMAIL``.
DEV_USER_HEADER = "X-Dev-User-Email"
DEV_USER_ENV = "TISPELL_DEV_USER_EMAIL"
DEFAULT_DEV_EMAIL = "dev@local"


def _env(key: str) -> str:
    return (os.environ.get(key) or "").strip()


def auth0_enabled() -> bool:
    """True only when every required Auth0 variable is set."""
    return all(_env(k) for k in AUTH0_REQUIRED)


def auth0_config() -> Dict[str, str]:
    return {
        "domain": _env("AUTH0_DOMAIN"),
        "client_id": _env("AUTH0_CLIENT_ID"),
        "client_secret": _env("AUTH0_CLIENT_SECRET"),
        "callback_url": _env("AUTH0_CALLBACK_URL"),  # optional; derived if blank
    }


def session_secret() -> str:
    """Key for the session middleware used during the OAuth dance."""
    return (os.environ.get("SESSION_SECRET")
            or os.environ.get("TISPELL_SESSION_SECRET")
            or "")


def admin_emails() -> Set[str]:
    """Lower-cased admin emails from ``TISPELL_ADMIN_EMAILS`` (comma-separated)."""
    raw = os.environ.get("TISPELL_ADMIN_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def email_is_admin(email: str) -> bool:
    return bool(email) and email.strip().lower() in admin_emails()


def role_for_email(email: str) -> str:
    """The role an email maps to, per the admin allow-list."""
    return ROLE_ADMIN if email_is_admin(email) else ROLE_ANNOTATOR


def dev_user_email(header_value: str = "") -> str:
    """The dev-fallback identity: request header, else env, else the default."""
    return (header_value or "").strip() or _env(DEV_USER_ENV) or DEFAULT_DEV_EMAIL
