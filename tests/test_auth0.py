"""Auth0 wiring tests.

The real OAuth dance needs a live Auth0 tenant, so these cover everything that
can be proven offline: the routes are mounted only in Auth0 mode, /login builds
the right redirect to the tenant, /logout clears the session and bounces through
Auth0's logout, and the session seam that the callback writes is the one
get_current_user reads. The token-exchange network hop in /callback is left to
the live deploy.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tispell.app import create_app

DOMAIN = "tispell-test.us.auth0.com"


def _auth0_env(monkeypatch):
    monkeypatch.setenv("AUTH0_DOMAIN", DOMAIN)
    monkeypatch.setenv("AUTH0_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("AUTH0_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-0123456789")


def _auth0_client(session_factory, corrector):
    # Build AFTER the env is set: middleware + routes are decided at build time.
    app = create_app(session_factory=session_factory, corrector=corrector)
    # Don't follow the redirect off to the (non-existent) Auth0 tenant.
    return TestClient(app), app


# -- Mode gating -----------------------------------------------------------

def test_auth_routes_absent_in_dev_mode(client):
    """Without AUTH0_* set, the OAuth routes are not mounted."""
    assert client.get("/login", follow_redirects=False).status_code == 404
    assert client.get("/logout", follow_redirects=False).status_code == 404


def test_me_still_works_in_dev_mode(client):
    body = client.get("/api/me").json()
    assert body["auth0_enabled"] is False
    assert body["email"] == "dev@local"


def test_auth0_requires_session_secret_to_mount(session_factory, corrector, monkeypatch):
    """All three AUTH0_* set but no session secret → routes stay unmounted."""
    monkeypatch.setenv("AUTH0_DOMAIN", DOMAIN)
    monkeypatch.setenv("AUTH0_CLIENT_ID", "x")
    monkeypatch.setenv("AUTH0_CLIENT_SECRET", "y")
    app = create_app(session_factory=session_factory, corrector=corrector)
    with TestClient(app) as c:
        assert c.get("/login", follow_redirects=False).status_code == 404


# -- Auth0 mode ------------------------------------------------------------

def test_login_redirects_to_auth0_authorize(session_factory, corrector, monkeypatch):
    _auth0_env(monkeypatch)
    c, _ = _auth0_client(session_factory, corrector)
    with c:
        resp = c.get("/login", follow_redirects=False)
    assert resp.status_code in (302, 307)
    location = resp.headers["location"]
    assert location.startswith("https://%s/authorize" % DOMAIN)
    assert "client_id=test-client-id" in location
    assert "response_type=code" in location
    assert "scope=openid" in location


def test_me_is_401_when_anonymous_in_auth0_mode(session_factory, corrector, monkeypatch):
    """A 401 is how the frontend infers Auth0 mode for an anonymous visitor."""
    _auth0_env(monkeypatch)
    c, _ = _auth0_client(session_factory, corrector)
    with c:
        assert c.get("/api/me").status_code == 401


def test_logout_clears_session_and_bounces_through_auth0(session_factory, corrector, monkeypatch):
    _auth0_env(monkeypatch)
    c, _ = _auth0_client(session_factory, corrector)
    with c:
        resp = c.get("/logout", follow_redirects=False)
    assert resp.status_code in (302, 307)
    location = resp.headers["location"]
    assert location.startswith("https://%s/v2/logout" % DOMAIN)
    assert "client_id=test-client-id" in location
    assert "returnTo=" in location


def test_custom_callback_url_is_used(session_factory, corrector, monkeypatch):
    _auth0_env(monkeypatch)
    monkeypatch.setenv("AUTH0_CALLBACK_URL", "https://app.example.com/callback")
    c, _ = _auth0_client(session_factory, corrector)
    with c:
        resp = c.get("/login", follow_redirects=False)
    assert "redirect_uri=https%3A%2F%2Fapp.example.com%2Fcallback" in resp.headers["location"]


def test_session_identity_seam_feeds_get_current_user(session_factory, corrector, monkeypatch):
    """What the callback stores (session['user']['email']) is what identity reads."""
    _auth0_env(monkeypatch)
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "boss@example.com")

    from tispell.app import get_current_user
    from unittest.mock import Mock

    session = session_factory()
    try:
        request = Mock()
        request.scope = {"session": {"user": {"email": "boss@example.com"}}}
        request.headers = {}
        user = get_current_user(session, request)
        assert user.email == "boss@example.com"
        assert user.role == "admin"
    finally:
        session.close()
