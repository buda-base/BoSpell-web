"""Smoke tests for the walking skeleton: the app boots and ``GET /api/me``
behaves for both an admin and an annotator via the current-user seam."""
from __future__ import annotations

from tispell.auth import DEV_USER_HEADER


def test_health_boots(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    # The disposable SQLite DB is reachable.
    assert body["database"] is True


def test_me_default_dev_user_is_annotator(client):
    resp = client.get("/api/me")
    assert resp.status_code == 200
    body = resp.json()
    assert body["email"] == "dev@local"
    assert body["role"] == "annotator"
    assert body["is_admin"] is False
    assert body["auth0_enabled"] is False
    assert body["reliability_score"] is None
    assert isinstance(body["id"], int)


def test_me_annotator_via_seam(client):
    resp = client.get("/api/me", headers={DEV_USER_HEADER: "annotator@example.com"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["email"] == "annotator@example.com"
    assert body["role"] == "annotator"
    assert body["is_admin"] is False


def test_me_admin_via_seam(client, monkeypatch):
    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", "boss@example.com, admin@example.com")
    resp = client.get("/api/me", headers={DEV_USER_HEADER: "admin@example.com"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["email"] == "admin@example.com"
    assert body["role"] == "admin"
    assert body["is_admin"] is True


def test_me_is_idempotent_upsert(client):
    """Repeated calls for the same identity reuse the one user row."""
    first = client.get("/api/me", headers={DEV_USER_HEADER: "same@example.com"}).json()
    second = client.get("/api/me", headers={DEV_USER_HEADER: "same@example.com"}).json()
    assert first["id"] == second["id"]


def test_role_follows_admin_allowlist_change(client, monkeypatch):
    """A user's role is re-derived from the allow-list on every call."""
    email = "shifts@example.com"
    before = client.get("/api/me", headers={DEV_USER_HEADER: email}).json()
    assert before["role"] == "annotator"

    monkeypatch.setenv("TISPELL_ADMIN_EMAILS", email)
    after = client.get("/api/me", headers={DEV_USER_HEADER: email}).json()
    assert after["id"] == before["id"]
    assert after["role"] == "admin"
    assert after["is_admin"] is True
