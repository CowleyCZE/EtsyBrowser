"""Bod 124: registr modelů a offline testy Cloudflare klienta.

Žádný test nevolá síť: HTTP vrstva je fake session s připravenými
odpověďmi. Živé generování se ověří až po zadání tokenu majitelem
a jeho konkrétním potvrzení.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json

import pytest
import requests
from PIL import Image

from automation import cloudflare_ai
from automation.cloudflare_ai import (
    CloudflareAIError,
    CloudflareConfigError,
    CloudflareWorkersAIClient,
)
from automation.model_registry import (
    CLOUDFLARE_FLUX_2_KLEIN_4B,
    ModelNotAllowed,
    estimate_neurons,
    require_allowed_model,
    validate_generation_params,
)

ACCOUNT_ID = "0123456789abcdef0123456789abcdef"
API_TOKEN = "test-token-never-log-me"


def png_bytes(width=32, height=48, color="teal") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def json_response(payload, status=200, headers=None):
    body = json.dumps(payload).encode("utf-8")
    return FakeResponse(
        status=status,
        body=body,
        headers={"Content-Type": "application/json", **(headers or {})},
    )


def success_response(image=None, **kwargs):
    encoded = base64.b64encode(image or png_bytes()).decode("ascii")
    return json_response(
        {"result": {"image": encoded}, "success": True,
         "errors": [], "messages": []},
        **kwargs,
    )


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code = status
        self._body = body
        self.headers = dict(headers or {})
        self.closed = False

    @property
    def content(self):
        return self._body

    def iter_content(self, chunk_size=1024):
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start:start + chunk_size]

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def make_client(outcomes, **kwargs):
    session = FakeSession(outcomes)
    sleeps = []
    client = CloudflareWorkersAIClient(
        ACCOUNT_ID, API_TOKEN, session=session,
        sleep=sleeps.append, **kwargs)
    return client, session, sleeps


def test_registr_povoli_jen_presny_komercni_model():
    spec = require_allowed_model()
    assert spec.model_id == CLOUDFLARE_FLUX_2_KLEIN_4B
    assert spec.license_name == "Apache License 2.0"
    assert spec.commercial_use is True
    assert spec.fixed_steps == 4
    assert require_allowed_model(CLOUDFLARE_FLUX_2_KLEIN_4B) is spec

    for blocked in (
        "flux",
        "flux-2-klein-4b",
        "black-forest-labs/flux.2-klein-4b",
        "@cf/black-forest-labs/flux-2-klein-9b",
        "@cf/black-forest-labs/flux-2-dev",
        "black-forest-labs/flux.1-dev",
        "@cf/black-forest-labs/FLUX-2-KLEIN-4B",
        "@cf/someone/unknown-model",
    ):
        with pytest.raises(ModelNotAllowed):
            require_allowed_model(blocked)

    with pytest.raises(ModelNotAllowed, match="Poskytovatel"):
        require_allowed_model(provider="pollinations")


def test_odhad_neuronu_a_validace_parametru():
    spec = require_allowed_model()
    assert estimate_neurons(spec, 1280, 1920) == 244.22
    assert estimate_neurons(spec, 1024, 1024) == 104.2
    assert estimate_neurons(spec, 512, 512, input_tiles=1) == 31.42

    params = validate_generation_params(
        spec, "  botanical poster  ", seed=42, guidance=1)
    assert params == {
        "prompt": "botanical poster",
        "width": 1280,
        "height": 1920,
        "seed": 42,
        "guidance": 1.0,
    }

    for kwargs in (
        {"prompt": ""},
        {"prompt": "x", "width": 255},
        {"prompt": "x", "height": 1921},
        {"prompt": "x", "width": 1280.5},
        {"prompt": "x", "seed": -1},
        {"prompt": "x", "guidance": 0},
        {"prompt": "x", "guidance": float("inf")},
    ):
        with pytest.raises(ValueError):
            validate_generation_params(spec, **kwargs)


def test_klient_odmitne_chybejici_nastaveni_a_zakazany_model():
    with pytest.raises(CloudflareConfigError, match="ACCOUNT_ID"):
        CloudflareWorkersAIClient("", API_TOKEN)
    with pytest.raises(CloudflareConfigError, match="API_TOKEN"):
        CloudflareWorkersAIClient(ACCOUNT_ID, "")
    with pytest.raises(ModelNotAllowed):
        CloudflareWorkersAIClient(
            ACCOUNT_ID, API_TOKEN,
            model_id="@cf/black-forest-labs/flux-2-klein-9b")

    client = CloudflareWorkersAIClient.from_env({
        "CLOUDFLARE_ACCOUNT_ID": ACCOUNT_ID,
        "CLOUDFLARE_API_TOKEN": API_TOKEN,
    }, session=FakeSession([]))
    assert client.spec.model_id == CLOUDFLARE_FLUX_2_KLEIN_4B


def test_uspesne_generovani_posle_multipart_a_metadata_bez_tajemstvi():
    image = png_bytes(64, 96)
    response = success_response(image)
    client, session, sleeps = make_client([response])

    result = client.generate_image(
        "quiet botanical poster, no text", seed=123, guidance=1.25)

    assert sleeps == []
    assert response.closed is True
    assert result.image.size == (64, 96)
    assert result.image_bytes == image
    call = session.calls[0]
    assert call["url"] == (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{ACCOUNT_ID}/ai/run/{CLOUDFLARE_FLUX_2_KLEIN_4B}")
    assert call["headers"]["Authorization"] == f"Bearer {API_TOKEN}"
    assert "Content-Type" not in call["headers"]
    assert call["timeout"] == cloudflare_ai.DEFAULT_TIMEOUT
    assert call["stream"] is True
    assert call["files"] == {
        "prompt": (None, "quiet botanical poster, no text"),
        "width": (None, "1280"),
        "height": (None, "1920"),
        "seed": (None, "123"),
        "guidance": (None, "1.25"),
    }
    metadata = result.metadata
    assert metadata["prompt"] == "quiet botanical poster, no text"
    assert "8k" not in metadata["prompt"]
    assert metadata["model"] == CLOUDFLARE_FLUX_2_KLEIN_4B
    assert metadata["steps"] == 4
    assert metadata["estimated_neurons"] == 244.22
    assert metadata["image_sha256"] == hashlib.sha256(image).hexdigest()
    assert metadata["attempts"] == 1
    serialized = json.dumps(metadata)
    assert API_TOKEN not in serialized
    assert ACCOUNT_ID not in serialized


def test_nahodny_seed_a_vynechana_guidance():
    client, session, _sleeps = make_client([success_response()])
    # Deterministický náhodný seed bez závislosti na systémové entropii.
    original = cloudflare_ai.secrets.randbelow
    cloudflare_ai.secrets.randbelow = lambda _limit: 777
    try:
        result = client.generate_image("poster")
    finally:
        cloudflare_ai.secrets.randbelow = original
    assert result.metadata["seed"] == 777
    assert result.metadata["guidance"] is None
    assert "guidance" not in session.calls[0]["files"]


def test_prime_obrazova_odpoved():
    image = png_bytes()
    response = FakeResponse(
        body=image, headers={"Content-Type": "image/png"})
    client, _session, _sleeps = make_client([response])
    result = client.generate_image("poster", seed=1)
    assert result.metadata["response_format"] == "image/png"
    assert result.image_bytes == image


def test_success_false_sanitizuje_tajemstvi_a_neopakuje():
    response = json_response({
        "result": None,
        "success": False,
        "errors": [{
            "code": 1000,
            "message": f"bad token {API_TOKEN} for {ACCOUNT_ID}",
        }],
        "messages": [],
    })
    client, session, sleeps = make_client([response])
    with pytest.raises(CloudflareAIError) as caught:
        client.generate_image("poster", seed=1)
    assert caught.value.code == "1000"
    assert API_TOKEN not in str(caught.value)
    assert ACCOUNT_ID not in str(caught.value)
    assert len(session.calls) == 1
    assert sleeps == []


def test_401_a_kvota_se_neopakuji():
    unauthorized = json_response(
        {"success": False,
         "errors": [{"code": 9109, "message": "Invalid access token"}]},
        status=401)
    client, session, _sleeps = make_client([unauthorized])
    with pytest.raises(CloudflareAIError) as caught:
        client.generate_image("poster", seed=1)
    assert caught.value.status == 401
    assert caught.value.retryable is False
    assert len(session.calls) == 1

    quota = json_response(
        {"success": False,
         "errors": [{"code": 4006,
                     "message": "Daily neuron quota exceeded"}]},
        status=429)
    client, session, sleeps = make_client([quota])
    with pytest.raises(CloudflareAIError) as caught:
        client.generate_image("poster", seed=1)
    assert caught.value.quota_exceeded is True
    assert caught.value.retryable is False
    assert len(session.calls) == 1
    assert sleeps == []


def test_429_a_503_se_opakuji_s_retry_after():
    rate_limited = json_response(
        {"success": False,
         "errors": [{"code": 429, "message": "Too many requests"}]},
        status=429, headers={"Retry-After": "7"})
    unavailable = json_response(
        {"success": False,
         "errors": [{"code": 503, "message": "Service unavailable"}]},
        status=503)
    client, session, sleeps = make_client(
        [rate_limited, unavailable, success_response()])

    result = client.generate_image("poster", seed=1)

    assert result.metadata["attempts"] == 3
    assert len(session.calls) == 3
    assert sleeps == [7.0, 2]


def test_connect_timeout_se_opakuje_read_timeout_ne():
    client, session, sleeps = make_client([
        requests.ConnectTimeout("connect failed"),
        success_response(),
    ])
    result = client.generate_image("poster", seed=1)
    assert result.metadata["attempts"] == 2
    assert len(session.calls) == 2
    assert sleeps == [1]

    client, session, sleeps = make_client([
        requests.ReadTimeout(f"timeout {API_TOKEN} {ACCOUNT_ID}"),
        success_response(),
    ])
    with pytest.raises(CloudflareAIError) as caught:
        client.generate_image("poster", seed=1)
    assert caught.value.retryable is False
    assert API_TOKEN not in str(caught.value)
    assert ACCOUNT_ID not in str(caught.value)
    assert len(session.calls) == 1
    assert sleeps == []


@pytest.mark.parametrize("payload,match", [
    ({"result": {}, "success": True}, "neobsahuje obrázek"),
    ({"result": {"image": "not-base64!"}, "success": True},
     "platný base64"),
    ({"result": {"image": base64.b64encode(b"not image").decode()},
      "success": True}, "platný obrázek"),
])
def test_vadna_odpoved_se_neopakuje(payload, match):
    client, session, sleeps = make_client([json_response(payload)])
    with pytest.raises(CloudflareAIError, match=match):
        client.generate_image("poster", seed=1)
    assert len(session.calls) == 1
    assert sleeps == []


def test_prilis_velka_odpoved_se_odmitne_pred_ctenim():
    response = FakeResponse(
        body=b"{}",
        headers={
            "Content-Type": "application/json",
            "Content-Length": str(cloudflare_ai.MAX_RESPONSE_BYTES + 1),
        })
    client, session, _sleeps = make_client([response])
    with pytest.raises(CloudflareAIError, match="limit"):
        client.generate_image("poster", seed=1)
    assert len(session.calls) == 1
