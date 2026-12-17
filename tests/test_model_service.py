"""The model web service (what runs on Modal) and the client that calls it."""
import httpx
import pytest
from fastapi.testclient import TestClient

from tispell.corrector import ModalCorrector
from tispell.model_service import MAX_TEXT_CHARS, create_service


class StubModel:
    model_version = "stub-1"
    status = "ready"

    def __init__(self):
        self.calls = []

    def correct(self, text):
        self.calls.append(text)
        if text == "boom":
            raise RuntimeError("model exploded")
        return {"corrected_text": text.replace("ཀ", "ག"), "confidence": None}


@pytest.fixture
def model():
    return StubModel()


@pytest.fixture
def client(model):
    return TestClient(create_service(model, "s3cret"))


AUTH = {"Authorization": "Bearer s3cret"}


def test_corrects_with_the_right_key(client):
    r = client.post("/", json={"text": "ཀ་ཀ།"}, headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"corrected_text": "ག་ག།", "confidence": None, "model_version": "stub-1"}


@pytest.mark.parametrize("headers", [
    {}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret"},
    {"Authorization": "Basic s3cret"}, {"Authorization": "Bearer "},
])
def test_refuses_without_the_right_key(client, model, headers):
    r = client.post("/", json={"text": "ཀ"}, headers=headers)
    assert r.status_code == 401
    assert model.calls == []                      # the model is never reached


@pytest.mark.parametrize("token", ["", "   ", None])
def test_refuses_to_start_without_a_token(model, token):
    with pytest.raises(RuntimeError, match="unauthenticated"):
        create_service(model, token or "")


def test_health_needs_no_key_and_shows_no_secret(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "model_version": "stub-1", "model": "ready"}


def test_bad_bodies_and_long_text(client, model):
    assert client.post("/", json={}, headers=AUTH).status_code == 422
    assert client.post("/", json={"text": 5}, headers=AUTH).status_code == 422
    r = client.post("/", json={"text": "ཀ" * (MAX_TEXT_CHARS + 1)}, headers=AUTH)
    assert r.status_code == 413
    assert model.calls == []


def test_a_model_failure_is_reported_not_hidden(client):
    r = client.post("/", json={"text": "boom"}, headers=AUTH)
    assert r.status_code == 500
    assert "model exploded" in r.json()["detail"]


def _via_client(service_app, token="s3cret"):
    """A ModalCorrector whose HTTP calls go to the in-process service."""
    tc = TestClient(service_app)
    corrector = ModalCorrector("http://modal.test/", token=token)

    def fake_post(url, json=None, headers=None, timeout=None):
        r = tc.post("/", json=json, headers=headers)
        return httpx.Response(r.status_code, json=r.json(), request=httpx.Request("POST", url))

    return corrector, fake_post


def test_the_client_talks_to_the_service(monkeypatch, model):
    corrector, fake_post = _via_client(create_service(model, "s3cret"))
    monkeypatch.setattr(httpx, "post", fake_post)
    out = corrector.correct("ཀ་ཀ།")
    assert out == {"corrected_text": "ག་ག།", "confidence": None}   # null confidence is fine
    assert corrector.timeout >= 60                                  # allows a cold start


def test_the_client_raises_on_a_wrong_key_instead_of_guessing(monkeypatch, model):
    corrector, fake_post = _via_client(create_service(model, "s3cret"), token="nope")
    monkeypatch.setattr(httpx, "post", fake_post)
    with pytest.raises(httpx.HTTPStatusError):
        corrector.correct("ཀ")
    assert model.calls == []


def test_the_client_keeps_a_numeric_confidence(monkeypatch):
    def post(url, json=None, headers=None, timeout=None):
        return httpx.Response(200, json={"corrected_text": "x", "confidence": 0.5},
                              request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx, "post", post)
    assert ModalCorrector("http://m.test").correct("x")["confidence"] == 0.5
