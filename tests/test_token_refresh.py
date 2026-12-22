"""Testy automatické obnovy Etsy tokenu (HTTP mockované, bez sítě)."""

import time
import types

import pytest
import requests

from automation.etsy_api import EtsyAuthError, EtsyClient


def _client(tmp_path, tokens):
    token_file = tmp_path / "etsy_tokens.json"
    token_file.write_text(_json(tokens), encoding="utf-8")
    return EtsyClient("key", "shop1", token_file=token_file), token_file


def _json(d):
    import json
    return json.dumps(d)


def _expired():
    return {"access_token": "old", "refresh_token": "r1", "expires_at_unix": int(time.time()) - 10}


def _fake_response(payload, ok=True, status=200):
    return types.SimpleNamespace(ok=ok, status_code=status, text="err", json=lambda: payload)


def test_refresh_saves_new_tokens(tmp_path, monkeypatch):
    client, token_file = _client(tmp_path, _expired())
    calls = []

    def fake_post(url, data=None, timeout=None):
        calls.append(data)
        return _fake_response({"access_token": "new", "refresh_token": "r2", "expires_in": 3600, "token_type": "Bearer"})

    monkeypatch.setattr("automation.etsy_api.requests.post", fake_post)
    client.refresh_access_token()

    assert calls and calls[0]["grant_type"] == "refresh_token" and calls[0]["refresh_token"] == "r1"
    saved = (token_file.read_text(encoding="utf-8"))
    assert '"access_token": "new"' in saved or '"access_token":"new"' in saved
    assert client.access_token == "new"
    assert client._token_is_fresh()


def test_fresh_token_is_not_refreshed(tmp_path, monkeypatch):
    fresh = _expired()
    fresh["expires_at_unix"] = int(time.time()) + 3600
    client, _ = _client(tmp_path, fresh)

    def fail_post(*a, **k):
        raise AssertionError("HTTP volání nemělo proběhnout")

    monkeypatch.setattr("automation.etsy_api.requests.post", fail_post)
    client.refresh_access_token()  # token jiného procesu čerstvý → žádné volání
    assert client.access_token == "old"


def test_another_process_refresh_is_respected(tmp_path, monkeypatch):
    client, token_file = _client(tmp_path, _expired())
    # Jiný proces mezitím obnovil tokeny (nový refresh token, čerstvá expirace)
    updated = {"access_token": "test-from-other-process", "refresh_token": "r-other", "expires_at_unix": int(time.time()) + 3600}
    token_file.write_text(_json(updated), encoding="utf-8")

    def fail_post(*a, **k):
        raise AssertionError("HTTP volání nemělo proběhnout")

    monkeypatch.setattr("automation.etsy_api.requests.post", fail_post)
    client.refresh_access_token()
    assert client.access_token == "test-from-other-process"


def test_missing_refresh_token_raises(tmp_path):
    # Prošlá expirace a žádný refresh token → nelze obnovit
    # (token bez expires_at je považován za čerstvý neznámou expiraci a obnovuje se až při 401)
    expired_no_refresh = {"access_token": "only-access", "expires_at_unix": int(time.time()) - 10}
    client, _ = _client(tmp_path, expired_no_refresh)
    with pytest.raises(EtsyAuthError):
        client.refresh_access_token()


def test_http_error_raises(tmp_path, monkeypatch):
    client, _ = _client(tmp_path, _expired())
    monkeypatch.setattr("automation.etsy_api.requests.post", lambda *a, **k: _fake_response({}, ok=False, status=400))
    with pytest.raises(EtsyAuthError):
        client.refresh_access_token()


def test_network_error_raises(tmp_path, monkeypatch):
    client, _ = _client(tmp_path, _expired())

    def fail_post(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr("automation.etsy_api.requests.post", fail_post)
    with pytest.raises(EtsyAuthError):
        client.refresh_access_token()
