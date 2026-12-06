"""Testy uploadu digitálních souborů na Etsy (HTTP mockované, bez sítě)."""

import json
import types

from automation.etsy_api import FILE_UPLOAD_TIMEOUT, EtsyClient


def _client(tmp_path):
    token_file = tmp_path / "etsy_tokens.json"
    token_file.write_text(json.dumps({"access_token": "t", "refresh_token": "r"}), encoding="utf-8")
    return EtsyClient("key", "shop1", token_file=token_file)


def _response(status=201):
    return types.SimpleNamespace(status_code=status, text="ok")


def test_upload_listing_file_default_timeout(tmp_path, monkeypatch):
    client = _client(tmp_path)
    captured = {}

    def fake_request(method, url, timeout=None, **kwargs):
        captured["timeout"] = timeout
        return _response()

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(client, "get_listing_files", lambda listing_id: [])
    path = tmp_path / "Part1.zip"
    path.write_bytes(b"x" * 100)

    assert client.upload_listing_file("123", str(path), rank=2) is True
    assert captured["timeout"] == FILE_UPLOAD_TIMEOUT
    assert captured["timeout"] == (10, 900)


def test_upload_listing_file_env_overrides_timeout(tmp_path, monkeypatch):
    client = _client(tmp_path)
    captured = {}

    def fake_request(method, url, timeout=None, **kwargs):
        captured["timeout"] = timeout
        return _response()

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(client, "get_listing_files", lambda listing_id: [])
    monkeypatch.setenv("ETSY_FILE_UPLOAD_TIMEOUT", "1800")
    path = tmp_path / "Part2.zip"
    path.write_bytes(b"x" * 100)

    assert client.upload_listing_file("123", str(path), rank=2) is True
    assert captured["timeout"] == (10, 1800)


def test_upload_listing_file_invalid_env_falls_back(tmp_path, monkeypatch):
    client = _client(tmp_path)
    captured = {}

    def fake_request(method, url, timeout=None, **kwargs):
        captured["timeout"] = timeout
        return _response()

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(client, "get_listing_files", lambda listing_id: [])
    monkeypatch.setenv("ETSY_FILE_UPLOAD_TIMEOUT", "neplatne")
    path = tmp_path / "Part3.zip"
    path.write_bytes(b"x" * 100)

    assert client.upload_listing_file("123", str(path), rank=2) is True
    assert captured["timeout"] == FILE_UPLOAD_TIMEOUT
