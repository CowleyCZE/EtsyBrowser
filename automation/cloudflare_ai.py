"""Klient Cloudflare Workers AI pro povolený obrazový model (bod 124).

Klient záměrně umí jen text-to-image přes model z allowlistu
``automation.model_registry``. Referenční obrázky zatím nepřijímá:
jejich původ a licence musí nejdřív řešit evidence v bodu 125.
Account ID a API token se čtou jen z lokálního prostředí, nikdy se
nezapisují do metadat ani logů a chybové hlášky poskytovatele se
před vrácením sanitizují.

Cloudflare pro FLUX.2 [klein] 4B vyžaduje multipart form data i
pro samotný prompt. Odpověď REST API je JSON obálka
``{result: {image: <base64>}, success, errors, messages}``;
defenzivně se přijme i přímá obrazová odpověď.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import requests
from PIL import Image, UnidentifiedImageError

try:  # balíčkový import z kořene projektu
    from automation.model_registry import (
        CLOUDFLARE_PROVIDER,
        MAX_SEED,
        ModelSpec,
        estimate_neurons,
        require_allowed_model,
        validate_generation_params,
    )
except ImportError:  # přímý import z automation/ (starší skripty)
    from model_registry import (  # type: ignore[no-redef]
        CLOUDFLARE_PROVIDER,
        MAX_SEED,
        ModelSpec,
        estimate_neurons,
        require_allowed_model,
        validate_generation_params,
    )

logger = logging.getLogger(__name__)

API_BASE_URL = "https://api.cloudflare.com/client/v4"
DEFAULT_TIMEOUT = (10, 180)
DEFAULT_MAX_ATTEMPTS = 3
MAX_RESPONSE_BYTES = 40 * 1024 * 1024
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_RETRY_WAIT_SECONDS = 180.0
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
ALLOWED_IMAGE_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})
_ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


class CloudflareAIError(RuntimeError):
    """Chyba Cloudflare Workers AI bez tajemství v hlášce."""

    def __init__(self, message: str, *, status: int | None = None,
                 code: str | None = None, retryable: bool = False,
                 quota_exceeded: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retryable = retryable
        self.quota_exceeded = quota_exceeded


class CloudflareConfigError(CloudflareAIError):
    """Chybí nebo je neplatné lokální nastavení Cloudflare."""


@dataclass(frozen=True)
class CloudflareImageResult:
    image: Image.Image
    image_bytes: bytes
    metadata: dict


def _sanitize(text: object, secrets_to_redact: tuple[str, ...] = ()) -> str:
    """Zkrátí text chyby a odstraní token/Account ID, pokud je echo-vrátil."""
    cleaned = str(text or "")
    for secret in secrets_to_redact:
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    cleaned = re.sub(r"Bearer\s+[A-Za-z0-9._~+/=-]+",
                     "Bearer [redacted]", cleaned, flags=re.IGNORECASE)
    cleaned = " ".join(cleaned.split())
    return cleaned[:500]


def _retry_after_seconds(headers) -> float | None:
    raw = ""
    try:
        raw = str((headers or {}).get("Retry-After")
                  or (headers or {}).get("retry-after") or "").strip()
    except AttributeError:
        return None
    if not raw:
        return None
    if raw.isdigit():
        return float(raw)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def _read_limited_response(response) -> bytes:
    headers = getattr(response, "headers", None) or {}
    try:
        declared = int(headers.get("Content-Length")
                       or headers.get("content-length") or 0)
    except (TypeError, ValueError):
        declared = 0
    if declared > MAX_RESPONSE_BYTES:
        raise CloudflareAIError(
            f"Odpověď Cloudflare má {declared} B, limit je "
            f"{MAX_RESPONSE_BYTES} B.")
    iter_content = getattr(response, "iter_content", None)
    if callable(iter_content):
        chunks = []
        total = 0
        for chunk in iter_content(chunk_size=1024 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise CloudflareAIError(
                    "Odpověď Cloudflare překročila limit "
                    f"{MAX_RESPONSE_BYTES} B.")
            chunks.append(chunk)
        return b"".join(chunks)
    content = getattr(response, "content", b"") or b""
    if len(content) > MAX_RESPONSE_BYTES:
        raise CloudflareAIError(
            f"Odpověď Cloudflare překročila limit {MAX_RESPONSE_BYTES} B.")
    return content


def _error_details(payload: object, secrets_to_redact) -> tuple[str, str | None]:
    messages: list[str] = []
    code: str | None = None
    if isinstance(payload, dict):
        errors = payload.get("errors")
        if isinstance(errors, list):
            for error in errors[:3]:
                if isinstance(error, dict):
                    if code is None and error.get("code") is not None:
                        code = str(error["code"])
                    message = error.get("message") or error.get("error")
                    if message:
                        messages.append(str(message))
                elif error:
                    messages.append(str(error))
        if not messages and payload.get("message"):
            messages.append(str(payload["message"]))
    return _sanitize("; ".join(messages), secrets_to_redact), code


def _is_quota_error(status: int | None, message: str,
                    code: str | None) -> bool:
    text = f"{code or ''} {message}".lower()
    return status in (402, 429) and any(
        marker in text for marker in (
            "neuron", "quota", "daily limit", "free allocation",
            "insufficient", "billing", "payment required",
        ))


class CloudflareWorkersAIClient:
    """Synchronní klient pro jeden povolený text-to-image model."""

    def __init__(self, account_id: str, api_token: str, *,
                 model_id: str | None = None,
                 timeout: tuple[float, float] = DEFAULT_TIMEOUT,
                 max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                 session=None,
                 sleep: Callable[[float], None] = time.sleep):
        self.spec: ModelSpec = require_allowed_model(
            model_id, provider=CLOUDFLARE_PROVIDER)
        self.account_id = str(account_id or "").strip()
        self._api_token = str(api_token or "").strip()
        if not _ACCOUNT_ID_RE.fullmatch(self.account_id):
            raise CloudflareConfigError(
                "Chybí nebo je neplatné CLOUDFLARE_ACCOUNT_ID "
                "v lokálním nastavení.")
        if not self._api_token or any(c.isspace() for c in self._api_token):
            raise CloudflareConfigError(
                "Chybí nebo je neplatný CLOUDFLARE_API_TOKEN "
                "v lokálním nastavení.")
        if int(max_attempts) < 1 or int(max_attempts) > 5:
            raise ValueError("Počet pokusů Cloudflare musí být 1–5.")
        self.timeout = timeout
        self.max_attempts = int(max_attempts)
        self._session = session
        self._sleep = sleep

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None,
                 **kwargs) -> CloudflareWorkersAIClient:
        env = os.environ if environ is None else environ
        return cls(
            env.get("CLOUDFLARE_ACCOUNT_ID", ""),
            env.get("CLOUDFLARE_API_TOKEN", ""),
            **kwargs,
        )

    @property
    def endpoint(self) -> str:
        account = quote(self.account_id, safe="")
        model = quote(self.spec.model_id, safe="@/-")
        return f"{API_BASE_URL}/accounts/{account}/ai/run/{model}"

    def _post(self, fields: dict[str, str]):
        headers = {
            "Authorization": f"Bearer {self._api_token}",
            "Accept": "application/json",
            "User-Agent": "EtsyBrowser/1.0",
        }
        # files={pole: (None, hodnota)} vynutí multipart/form-data
        # bez nahrávání souboru; data={...} by poslalo urlencoded.
        multipart = {name: (None, value) for name, value in fields.items()}
        post = self._session.post if self._session is not None else requests.post
        return post(
            self.endpoint,
            headers=headers,
            files=multipart,
            timeout=self.timeout,
            stream=True,
        )

    def _decode_image(self, image_bytes: bytes) -> Image.Image:
        if not image_bytes:
            raise CloudflareAIError("Cloudflare vrátil prázdný obrázek.")
        if len(image_bytes) > MAX_IMAGE_BYTES:
            raise CloudflareAIError(
                f"Obrázek z Cloudflare má {len(image_bytes)} B, limit je "
                f"{MAX_IMAGE_BYTES} B.")
        try:
            with Image.open(io.BytesIO(image_bytes)) as opened:
                image_format = (opened.format or "").upper()
                if image_format not in ALLOWED_IMAGE_FORMATS:
                    raise CloudflareAIError(
                        "Cloudflare vrátil nepodporovaný formát obrázku "
                        f"{image_format or 'neznámý'}.")
                if opened.width * opened.height > self.spec.max_pixels:
                    raise CloudflareAIError(
                        f"Obrázek {opened.width}x{opened.height} "
                        "překračuje pixelový limit registru.")
                opened.load()
                image = opened.copy()
                image.format = image_format
                return image
        except CloudflareAIError:
            raise
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise CloudflareAIError(
                "Odpověď Cloudflare není platný obrázek.") from exc

    def _parse_response(self, response) -> tuple[bytes, str]:
        status = int(getattr(response, "status_code", 0) or 0)
        headers = getattr(response, "headers", None) or {}
        content_type = str(headers.get("Content-Type")
                           or headers.get("content-type") or "").lower()
        body = _read_limited_response(response)
        secrets_to_redact = (self._api_token, self.account_id)

        if 200 <= status < 300 and content_type.startswith("image/"):
            return body, content_type.split(";", 1)[0]

        payload = None
        if body:
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                payload = None

        if isinstance(payload, dict) and payload.get("success") is False:
            message, code = _error_details(payload, secrets_to_redact)
            quota = _is_quota_error(status, message, code)
            raise CloudflareAIError(
                "Cloudflare Workers AI odmítl generování"
                + (f": {message}" if message else "."),
                status=status or None,
                code=code,
                retryable=status in RETRYABLE_STATUSES and not quota,
                quota_exceeded=quota,
            )

        if not 200 <= status < 300:
            message, code = _error_details(payload, secrets_to_redact)
            if not message and body:
                message = _sanitize(
                    body[:500].decode("utf-8", errors="replace"),
                    secrets_to_redact)
            quota = _is_quota_error(status, message, code)
            retryable = status in RETRYABLE_STATUSES and not quota
            raise CloudflareAIError(
                f"Cloudflare Workers AI vrátil HTTP {status}"
                + (f": {message}" if message else "."),
                status=status or None,
                code=code,
                retryable=retryable,
                quota_exceeded=quota,
            )

        image_value = None
        if isinstance(payload, dict):
            result = payload.get("result")
            if isinstance(result, dict):
                image_value = result.get("image") or result.get("b64_json")
            elif isinstance(result, str):
                image_value = result
            if image_value is None:
                image_value = payload.get("image")
        if not isinstance(image_value, str) or not image_value.strip():
            raise CloudflareAIError(
                "Odpověď Cloudflare neobsahuje obrázek v result.image.")
        encoded = image_value.strip()
        if encoded.startswith("data:") and "," in encoded:
            encoded = encoded.split(",", 1)[1]
        try:
            image_bytes = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise CloudflareAIError(
                "Obrázek v odpovědi Cloudflare není platný base64.") from exc
        return image_bytes, "application/json;base64"

    def generate_image(self, prompt: str, *, width: int = 1280,
                       height: int = 1920, seed: int | None = None,
                       guidance: float | None = None
                       ) -> CloudflareImageResult:
        """Vygeneruje jeden obrázek; prompt se nijak tiše nedoplňuje."""
        params = validate_generation_params(
            self.spec, prompt, width=width, height=height,
            seed=seed, guidance=guidance)
        actual_seed = params["seed"]
        if actual_seed is None:
            actual_seed = secrets.randbelow(MAX_SEED + 1)
        fields = {
            "prompt": params["prompt"],
            "width": str(params["width"]),
            "height": str(params["height"]),
            "seed": str(actual_seed),
        }
        if params["guidance"] is not None:
            fields["guidance"] = format(params["guidance"], ".12g")
        estimated_neurons = estimate_neurons(
            self.spec, params["width"], params["height"])

        last_error: CloudflareAIError | None = None
        for attempt in range(1, self.max_attempts + 1):
            response = None
            try:
                logger.info(
                    "Cloudflare Workers AI generování: model=%s %sx%s "
                    "seed=%s pokus=%s/%s odhad_neuronů=%s",
                    self.spec.model_id, params["width"], params["height"],
                    actual_seed, attempt, self.max_attempts,
                    estimated_neurons)
                response = self._post(fields)
                image_bytes, response_format = self._parse_response(response)
                image = self._decode_image(image_bytes)
            except requests.ConnectTimeout as exc:
                # Spojení se vůbec nenavázalo, požadavek se nemohl
                # zpracovat ani započítat do kvóty.
                last_error = CloudflareAIError(
                    "Nepodařilo se připojit ke Cloudflare Workers AI.",
                    retryable=True)
                logger.warning(
                    "Cloudflare Workers AI connect timeout, pokus %s/%s",
                    attempt, self.max_attempts)
                if attempt >= self.max_attempts:
                    raise last_error from exc
                self._sleep(min(2 ** (attempt - 1), 8))
                continue
            except requests.RequestException as exc:
                # Read timeout / reset po odeslání může znamenat, že
                # generování proběhlo a kvóta se započítala. Opakování
                # by mohlo tiše spotřebovat další neurony.
                message = _sanitize(
                    exc, (self._api_token, self.account_id))
                raise CloudflareAIError(
                    "Spojení s Cloudflare Workers AI selhalo"
                    + (f": {message}" if message else "."),
                    retryable=False) from exc
            except CloudflareAIError as exc:
                last_error = exc
                if not exc.retryable or attempt >= self.max_attempts:
                    raise
                retry_after = _retry_after_seconds(
                    getattr(response, "headers", None))
                delay = retry_after if retry_after is not None else min(
                    2 ** (attempt - 1), 8)
                delay = min(max(delay, 0.0), MAX_RETRY_WAIT_SECONDS)
                logger.warning(
                    "Cloudflare Workers AI HTTP %s, další pokus za %.1f s",
                    exc.status, delay)
                if delay:
                    self._sleep(delay)
                continue
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()

            metadata = {
                "provider": "Cloudflare Workers AI",
                "provider_id": CLOUDFLARE_PROVIDER,
                "model": self.spec.model_id,
                "model_license": self.spec.license_name,
                "model_license_url": self.spec.license_url,
                "model_card_url": self.spec.model_card_url,
                "provider_terms_url": self.spec.provider_terms_url,
                "provider_data_usage_url": self.spec.provider_data_usage_url,
                "registry_version": self.spec.public_dict()["registry_version"],
                "registry_verified_on": self.spec.verified_on,
                "prompt": params["prompt"],
                "seed": actual_seed,
                "guidance": params["guidance"],
                "steps": self.spec.fixed_steps,
                "requested_width": params["width"],
                "requested_height": params["height"],
                "actual_width": image.width,
                "actual_height": image.height,
                "image_format": image.format,
                "image_bytes": len(image_bytes),
                "image_sha256": hashlib.sha256(image_bytes).hexdigest(),
                "estimated_neurons": estimated_neurons,
                "attempts": attempt,
                "response_format": response_format,
                "generated_at": datetime.now(UTC).isoformat(
                    timespec="seconds"),
            }
            return CloudflareImageResult(
                image=image, image_bytes=image_bytes, metadata=metadata)

        # Sem se tok dostane jen při max_attempts < 1, což konstruktor
        # odmítá; explicitní chyba je bezpečnější než návrat None.
        raise last_error or CloudflareAIError(
            "Generování přes Cloudflare Workers AI se nepodařilo.")
