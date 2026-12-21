"""Testy zálohy textových úloh přes OpenRouter (mockované requests.post, bez sítě).

Záloha smí volat jen připnutý bezplatný model :free, přesně jednou,
a jen při selhání Groqu. Bez klíče / při vypnuté záloze se chování
nemění (propadne původní chyba Groqu).
"""

import io
import json
import urllib.error

import pytest

from automation import super_robot as sr
from gui import core, diagnostics


class FakeGroqClient:
    """Groq klient, který buď vrátí text, nebo vyhodí zadanou chybu."""

    def __init__(self, error=None, content="groq text"):
        self.error = error
        self.content = content
        self.calls = []
        outer = self

        class _Completions:
            def create(self, messages, model):
                outer.calls.append(model)
                if outer.error is not None:
                    raise outer.error
                message = type("M", (), {"content": outer.content})()
                choice = type("C", (), {"message": message})()
                return type("R", (), {"choices": [choice]})()

        self.chat = type("Chat", (), {"completions": _Completions()})()


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


def ok_payload(content="openrouter text"):
    return {
        "model": "google/gemma-4-31b-it:free",
        "provider": "Google AI Studio",
        "choices": [{"message": {"content": content}}],
    }


@pytest.fixture
def openrouter_on(monkeypatch):
    """Zapnutá záloha s falešným klíčem; config se v testu nenačítá z disku."""
    monkeypatch.setattr(sr, "_PROJECT_CONFIG", {})
    monkeypatch.setattr(sr, "OPENROUTER_ENABLED", True)
    monkeypatch.setattr(sr, "OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setattr(sr, "OPENROUTER_MODEL", "google/gemma-4-31b-it:free")
    monkeypatch.setattr(sr, "OPENROUTER_TIMEOUT", 42.0)
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return FakeResponse(200, ok_payload())

    monkeypatch.setattr(sr.requests, "post", fake_post)
    return calls


def test_fallback_after_groq_failure(openrouter_on):
    client = FakeGroqClient(error=RuntimeError("429 rate limit"))
    assert sr.groq_complete(client, "SEO prompt") == "openrouter text"
    assert len(openrouter_on) == 1  # přesně jeden záložní pokus


def test_fallback_request_shape(openrouter_on):
    sr.openrouter_complete("SEO prompt")
    (call,) = openrouter_on
    assert call["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer test-key-not-real"
    assert call["timeout"] == 42.0
    body = call["json"]
    assert body["model"].endswith(":free")
    assert body["messages"] == [{"role": "user", "content": "SEO prompt"}]
    assert body["provider"] == {"data_collection": "deny"}
    assert "models" not in body  # žádný fallback na placené modely


def test_groq_success_never_calls_openrouter(openrouter_on):
    client = FakeGroqClient(content="groq text")
    assert sr.groq_complete(client, "SEO prompt") == "groq text"
    assert openrouter_on == []


def test_missing_groq_client_uses_fallback(openrouter_on):
    # Chybějící GROQ_API_KEY = klient None; záloha převezme úlohu.
    assert sr.groq_complete(None, "SEO prompt") == "openrouter text"
    assert len(openrouter_on) == 1


def test_paid_model_is_rejected_without_call(openrouter_on, monkeypatch):
    monkeypatch.setattr(sr, "OPENROUTER_MODEL", "google/gemma-4-31b-it")  # bez :free
    with pytest.raises(RuntimeError, match=":free"):
        sr.openrouter_complete("SEO prompt")
    assert openrouter_on == []  # žádné placené volání


def test_router_model_is_rejected(openrouter_on, monkeypatch):
    monkeypatch.setattr(sr, "OPENROUTER_MODEL", "openrouter/free")  # náhodný router ne
    with pytest.raises(RuntimeError, match=":free"):
        sr.openrouter_complete("SEO prompt")
    assert openrouter_on == []


def test_missing_key_propagates_original_groq_error(openrouter_on, monkeypatch):
    monkeypatch.setattr(sr, "OPENROUTER_API_KEY", "")
    client = FakeGroqClient(error=RuntimeError("429 rate limit"))
    with pytest.raises(RuntimeError, match="429 rate limit"):
        sr.groq_complete(client, "SEO prompt")
    assert openrouter_on == []


def test_disabled_fallback_propagates_original_groq_error(openrouter_on, monkeypatch):
    monkeypatch.setattr(sr, "OPENROUTER_ENABLED", False)
    client = FakeGroqClient(error=RuntimeError("Groq down"))
    with pytest.raises(RuntimeError, match="Groq down"):
        sr.groq_complete(client, "SEO prompt")
    assert openrouter_on == []


def test_openrouter_429_reports_both_errors_once(openrouter_on, monkeypatch):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(url)
        return FakeResponse(429, {"error": {"message": "free limit exceeded"}})

    monkeypatch.setattr(sr.requests, "post", fake_post)
    client = FakeGroqClient(error=RuntimeError("429 groq"))
    with pytest.raises(RuntimeError) as excinfo:
        sr.groq_complete(client, "SEO prompt")
    message = str(excinfo.value)
    assert "Groq" in message and "OpenRouter" in message and "429" in message
    assert len(calls) == 1  # neúspěšné pokusy se počítají do limitu: neopakovat


def test_openrouter_malformed_response(openrouter_on, monkeypatch):
    monkeypatch.setattr(sr.requests, "post",
                        lambda *a, **k: FakeResponse(200, {"choices": []}))
    with pytest.raises(RuntimeError, match="neobsahuje text"):
        sr.openrouter_complete("SEO prompt")


def test_settings_rejects_paid_openrouter_model():
    class Form(dict):
        def getlist(self, name):
            return []

    errors = core.apply_settings(Form({"openrouter_model": "openai/gpt-5"}))
    assert any(":free" in e for e in errors)


def test_env_fields_include_openrouter_key_as_secret():
    fields = {key: secret for _file, key, _label, secret in core.ENV_FIELDS}
    assert fields.get("OPENROUTER_API_KEY") is True


def test_diagnostics_reads_daily_free_limit(monkeypatch):
    payload = {"data": {"free_model_daily_requests": {"used": 3, "limit": 50, "remaining": 47}}}

    class FakeUrlopen:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(payload).encode("utf-8")

    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["auth"] = req.headers.get("Authorization")
        return FakeUrlopen()

    monkeypatch.setattr(diagnostics.urllib.request, "urlopen", fake_urlopen)
    ok, detail = diagnostics._openrouter_key_check("test-key-not-real")
    assert ok is True
    assert "47" in detail and "50" in detail
    assert seen["url"] == "https://openrouter.ai/api/v1/key"
    assert "test-key-not-real" not in detail  # klíč se nikdy nevypisuje


def test_diagnostics_rejected_key(monkeypatch):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", None, io.BytesIO(b""))

    monkeypatch.setattr(diagnostics.urllib.request, "urlopen", fake_urlopen)
    ok, detail = diagnostics._openrouter_key_check("bad-key")
    assert ok is False
    assert "401" in detail
