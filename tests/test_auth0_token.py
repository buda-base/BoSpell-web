"""The SPA bearer-token identity path (Auth0 access token verified via JWKS).

The real verification needs a live tenant and PyJWT, so these tests monkeypatch
``verify_access_token`` to return canned claims and assert the HTTP seam does the
right thing: a valid bearer token signs you in and auto-provisions your user, a
bad one is a 401, and no token is still anonymous.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from tispell import auth0_token


def _enable(monkeypatch):
    monkeypatch.setenv("AUTH0_DOMAIN", "tispell-test.us.auth0.com")
    monkeypatch.setenv("AUTH0_AUDIENCE", "https://api.tispell.test")


# -- pure claim helpers -----------------------------------------------------
def test_email_from_claims_standard_and_namespaced():
    assert auth0_token.email_from_claims({"email": "A@B.COM"}) == "a@b.com"
    assert auth0_token.email_from_claims(
        {"https://tispell/email": "Ns@B.com"}) == "ns@b.com"
    assert auth0_token.email_from_claims({"sub": "auth0|1"}) == ""


def test_email_from_bearer_ignores_absent_or_non_bearer():
    assert auth0_token.email_from_bearer(None) == ""
    assert auth0_token.email_from_bearer("") == ""
    assert auth0_token.email_from_bearer("Basic abc") == ""
    assert auth0_token.email_from_bearer("Bearer   ") == ""


def test_api_enabled_needs_both_vars(monkeypatch):
    monkeypatch.delenv("AUTH0_AUDIENCE", raising=False)
    monkeypatch.setenv("AUTH0_DOMAIN", "x.auth0.com")
    assert auth0_token.api_enabled() is False
    monkeypatch.setenv("AUTH0_AUDIENCE", "https://api")
    assert auth0_token.api_enabled() is True


# -- the /api/me bearer path ------------------------------------------------
def test_me_signs_in_via_valid_bearer_token(client, monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(
        auth0_token, "verify_access_token",
        lambda token: {"sub": "auth0|42", "email": "Reviewer@Example.com"})

    resp = client.get("/api/me", headers={"Authorization": "Bearer good.jwt.here"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["email"] == "reviewer@example.com"  # lower-cased from the claim
    assert body["role"] == "annotator"
    assert body["auth0_enabled"] is True


def test_bearer_token_auto_provisions_once(client, monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(
        auth0_token, "verify_access_token",
        lambda token: {"email": "newbie@example.com"})
    first = client.get("/api/me", headers={"Authorization": "Bearer t"}).json()
    second = client.get("/api/me", headers={"Authorization": "Bearer t"}).json()
    assert first["id"] == second["id"]  # one row, created on first sight


def test_admin_allowlist_applies_to_bearer_identity(client, monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "boss@example.com")
    monkeypatch.setattr(
        auth0_token, "verify_access_token",
        lambda token: {"email": "boss@example.com"})
    body = client.get("/api/me", headers={"Authorization": "Bearer t"}).json()
    assert body["role"] == "admin"
    assert body["is_admin"] is True


def test_invalid_bearer_token_is_401(client, monkeypatch):
    _enable(monkeypatch)

    def _boom(token):
        raise HTTPException(status_code=401, detail="Invalid token")

    monkeypatch.setattr(auth0_token, "verify_access_token", _boom)
    resp = client.get("/api/me", headers={"Authorization": "Bearer bad"})
    assert resp.status_code == 401


def test_no_token_in_auth0_mode_is_anonymous(client, monkeypatch):
    _enable(monkeypatch)
    # No Authorization header, no session cookie → not signed in.
    resp = client.get("/api/me")
    assert resp.status_code == 401
