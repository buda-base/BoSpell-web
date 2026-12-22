"""The model web service (what runs on Modal) and the client that calls it."""
import httpx
import pytest
from fastapi.testclient import TestClient

from tispell.corrector import ModalCorrector
from tispell.model_service import MAX_SCORE_TEXTS, MAX_TEXT_CHARS, create_service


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

    def score(self, texts):
        self.calls.append(list(texts))
        if texts == ["boom"]:
            raise RuntimeError("model exploded")
        return [None if t == "།" else -float(len(t)) for t in texts]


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
    assert r.json() == {"status": "ok", "model_version": "stub-1", "model": "stub-1",
                        "model_status": "ready"}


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

    def handler(request):
        r = tc.post("/", content=request.content, headers=dict(request.headers))
        return httpx.Response(r.status_code, json=r.json())

    return ModalCorrector("http://modal.test/", token=token,
                          transport=httpx.MockTransport(handler))


def test_the_client_talks_to_the_service(monkeypatch, model):
    corrector = _via_client(create_service(model, "s3cret"))
    out = corrector.correct("ཀ་ཀ།")
    assert out == {"corrected_text": "ག་ག།", "confidence": None}   # null confidence is fine
    assert corrector.timeout >= 60                                  # allows a cold start


def test_the_client_raises_on_a_wrong_key_instead_of_guessing(monkeypatch, model):
    corrector = _via_client(create_service(model, "s3cret"), token="nope")
    with pytest.raises(httpx.HTTPStatusError):
        corrector.correct("ཀ")
    assert model.calls == []


def test_the_client_keeps_a_numeric_confidence(monkeypatch):
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"corrected_text": "x", "confidence": 0.5}))
    assert ModalCorrector("http://m.test", transport=transport).correct("x")["confidence"] == 0.5


# ---- /score (BoCritic's fluency weigher) --------------------------------

def test_scores_each_text_in_order_with_the_right_key(client, model):
    r = client.post("/score", json={"texts": ["ཀཀ", "།", "ཀ"]}, headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"scores": [-2.0, None, -1.0], "model": "stub-1", "model_version": "stub-1"}
    assert model.calls == [["ཀཀ", "།", "ཀ"]]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_score_refuses_without_the_right_key(client, model, headers):
    assert client.post("/score", json={"texts": ["ཀ"]}, headers=headers).status_code == 401
    assert model.calls == []


def test_score_limits_and_bad_bodies(client, model):
    assert client.post("/score", json={"text": "ཀ"}, headers=AUTH).status_code == 422
    too_many = {"texts": ["ཀ"] * (MAX_SCORE_TEXTS + 1)}
    assert client.post("/score", json=too_many, headers=AUTH).status_code == 413
    too_long = {"texts": ["ཀ" * (MAX_TEXT_CHARS + 1)]}
    assert client.post("/score", json=too_long, headers=AUTH).status_code == 413
    assert model.calls == []


def test_score_failure_is_reported(client):
    r = client.post("/score", json={"texts": ["boom"]}, headers=AUTH)
    assert r.status_code == 500 and "model exploded" in r.json()["detail"]


def test_a_model_without_scores_says_so():
    class CorrectOnly:
        model_version = "x"

        def correct(self, text):
            return {"corrected_text": text, "confidence": None}

    c = TestClient(create_service(CorrectOnly(), "s3cret"))
    assert c.post("/score", json={"texts": ["ཀ"]}, headers=AUTH).status_code == 501
