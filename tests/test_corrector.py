"""Tests for the corrector seam: the fake, and the Modal HTTP client wiring.

The Modal client is exercised WITHOUT a running model (or even httpx installed)
by injecting a fake ``httpx`` module — we only need to prove the request shape
and response parsing, i.e. that the backend will talk to the deployed endpoint
correctly once ``TISPELL_MODAL_URL`` is set.
"""
from __future__ import annotations

import sys
import types

from tispell.corrector import (FAKE_MODEL_VERSION, FakeCorrector,
                               LocalSpellCorrector, ModalCorrector,
                               default_corrector)


def test_fake_corrector_is_deterministic():
    c = FakeCorrector()
    a = c.correct("ཀ  ཁ།")
    b = c.correct("ཀ  ཁ།")
    assert a == b
    assert a["corrected_text"] == "ཀ ཁ།"      # internal double space collapsed
    assert 0.0 <= a["confidence"] <= 1.0
    assert c.model_version == FAKE_MODEL_VERSION


def _install_fake_httpx(monkeypatch, response_json):
    calls = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return response_json

    class Client:
        def __init__(self, timeout=None, **_):
            calls["timeout"] = timeout
            calls["clients"] = calls.get("clients", 0) + 1

        def post(self, url, json=None, headers=None):
            calls.update(url=url, json=json, headers=headers or {})
            calls["posts"] = calls.get("posts", 0) + 1
            return FakeResponse()

    fake = types.ModuleType("httpx")
    fake.Client = Client
    monkeypatch.setitem(sys.modules, "httpx", fake)
    return calls


def test_modal_corrector_posts_text_and_parses_response(monkeypatch):
    calls = _install_fake_httpx(
        monkeypatch, {"corrected_text": "ཀ ཁ།", "confidence": 0.87})
    c = ModalCorrector("https://x.modal.run", token="sekret", model_version="tibetan-byt5-v12b")

    out = c.correct("ཀ  ཁ།")

    assert out == {"corrected_text": "ཀ ཁ།", "confidence": 0.87}
    assert calls["url"] == "https://x.modal.run"
    assert calls["json"] == {"text": "ཀ  ཁ།"}
    assert calls["headers"]["Authorization"] == "Bearer sekret"
    assert c.model_version == "tibetan-byt5-v12b"


def test_modal_corrector_reuses_one_connection_for_many_sentences(monkeypatch):
    calls = _install_fake_httpx(monkeypatch, {"corrected_text": "x", "confidence": None})
    c = ModalCorrector("https://x.modal.run", token="t")
    for _ in range(5):
        c.correct("ཀ")
    assert calls["posts"] == 5
    assert calls["clients"] == 1          # one client (one TLS session), not one per call


def test_modal_corrector_parallel_comes_from_env(monkeypatch):
    monkeypatch.delenv("TISPELL_MODAL_PARALLEL", raising=False)
    assert ModalCorrector("https://x").max_parallel == 3
    monkeypatch.setenv("TISPELL_MODAL_PARALLEL", "1")
    assert ModalCorrector("https://x").max_parallel == 1
    monkeypatch.setenv("TISPELL_MODAL_PARALLEL", "junk")
    assert ModalCorrector("https://x").max_parallel == 3


def test_modal_corrector_without_token_sends_no_auth_header(monkeypatch):
    calls = _install_fake_httpx(
        monkeypatch, {"corrected_text": "x", "confidence": 1.0})
    ModalCorrector("https://x.modal.run").correct("ཀ")
    assert "Authorization" not in calls["headers"]


def test_default_corrector_is_fake_without_modal_url(monkeypatch):
    monkeypatch.delenv("TISPELL_MODAL_URL", raising=False)
    monkeypatch.delenv("TISPELL_LOCAL", raising=False)
    assert isinstance(default_corrector(), FakeCorrector)


def test_default_corrector_uses_local_pipeline_when_asked(monkeypatch):
    monkeypatch.setenv("TISPELL_LOCAL", "1")
    monkeypatch.setenv("TISPELL_MODAL_URL", "https://x.modal.run")
    corrector = default_corrector()
    assert isinstance(corrector, LocalSpellCorrector)
    assert corrector.model_version == "tibetan-byt5-v12b"


def test_local_corrector_keeps_real_edits_and_the_line_break(monkeypatch):
    corrector = LocalSpellCorrector()

    def fake_detailed(texts, **kwargs):
        assert texts == ["རྒྱུྦ་འདེ"]
        assert kwargs["check_words"] is True
        assert kwargs["fix_particles"] is True
        return [{"corrected": "རྒྱུད་དེ"}]

    monkeypatch.setattr(corrector, "_correct_detailed", fake_detailed)
    out = corrector.correct("རྒྱུྦ་འདེ\n")
    assert out["corrected_text"] == "རྒྱུད་དེ\n"
    assert out["confidence"] is None


def test_default_corrector_uses_modal_when_url_set(monkeypatch):
    monkeypatch.setenv("TISPELL_MODAL_URL", "https://x.modal.run")
    monkeypatch.setenv("TISPELL_MODEL_VERSION", "tibetan-byt5-v12b")
    c = default_corrector()
    assert isinstance(c, ModalCorrector)
    assert c.base_url == "https://x.modal.run"
    assert c.model_version == "tibetan-byt5-v12b"
