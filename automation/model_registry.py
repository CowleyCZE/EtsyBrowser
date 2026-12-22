"""Verzovaný registr povolených generativních modelů (bod 124).

Registr je allowlist, ne katalog všeho, co poskytovatel nabízí.
Pro komerční výrobu EtsyBrowseru smí projít jen přesné kanonické
ID modelu, u kterého je v repozitáři zapsaná licence, podmínky
poskytovatele a datum ověření. Alias, jiná varianta téhož modelu
ani model s nekomerční licencí se odmítne ještě před síťovým
voláním (fail-closed).

Ověřeno 22. 12. 2026:
- Cloudflare model a multipart parametry:
  https://developers.cloudflare.com/workers-ai/models/flux-2-klein-4b/
  https://developers.cloudflare.com/changelog/post/2026-01-15-flux-2-klein-4b-workers-ai/
- Cloudflare ceny a bezplatná alokace:
  https://developers.cloudflare.com/workers-ai/platform/pricing/
- Cloudflare podmínky a data usage:
  https://www.cloudflare.com/service-specific-terms-developer-platform/
  https://developers.cloudflare.com/workers-ai/platform/data-usage/
- Black Forest Labs model card a Apache 2.0:
  https://huggingface.co/black-forest-labs/FLUX.2-klein-4B/blob/main/README.md
  https://www.apache.org/licenses/LICENSE-2.0
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

REGISTRY_VERSION = 1
REGISTRY_VERIFIED_ON = "2026-12-22"

CLOUDFLARE_PROVIDER = "cloudflare_workers_ai"
CLOUDFLARE_FLUX_2_KLEIN_4B = "@cf/black-forest-labs/flux-2-klein-4b"
DEFAULT_IMAGE_MODEL = CLOUDFLARE_FLUX_2_KLEIN_4B

# Limity konkrétního modelu na Cloudflare (šířka/výška 256–1920).
# Celkový pixelový strop drží odpověď i paměť notebooku v rozumných
# mezích; 1920×1920 je největší čtverec, který model přijímá.
MAX_PROMPT_CHARS = 4_000
MAX_SEED = 2**31 - 1
MAX_GUIDANCE = 20.0


class ModelNotAllowed(ValueError):
    """Model není v allowlistu pro komerční výrobu."""


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model_id: str
    display_name: str
    license_name: str
    license_url: str
    model_card_url: str
    provider_terms_url: str
    provider_data_usage_url: str
    commercial_use: bool
    fixed_steps: int | None
    min_width: int
    max_width: int
    min_height: int
    max_height: int
    max_pixels: int
    tile_size: int
    output_neurons_per_tile: float
    input_neurons_per_tile: float
    verified_on: str = REGISTRY_VERIFIED_ON
    notes: str = ""

    def public_dict(self) -> dict:
        """Metadata registru bez tajemství, vhodná pro evidenci původu."""
        data = asdict(self)
        data["registry_version"] = REGISTRY_VERSION
        return data


_ALLOWED_MODELS = (
    ModelSpec(
        provider=CLOUDFLARE_PROVIDER,
        model_id=CLOUDFLARE_FLUX_2_KLEIN_4B,
        display_name="FLUX.2 [klein] 4B (Cloudflare Workers AI)",
        license_name="Apache License 2.0",
        license_url="https://www.apache.org/licenses/LICENSE-2.0",
        model_card_url=(
            "https://huggingface.co/black-forest-labs/"
            "FLUX.2-klein-4B/blob/main/README.md"
        ),
        provider_terms_url=(
            "https://www.cloudflare.com/"
            "service-specific-terms-developer-platform/"
        ),
        provider_data_usage_url=(
            "https://developers.cloudflare.com/"
            "workers-ai/platform/data-usage/"
        ),
        commercial_use=True,
        fixed_steps=4,
        min_width=256,
        max_width=1920,
        min_height=256,
        max_height=1920,
        max_pixels=1920 * 1920,
        tile_size=512,
        output_neurons_per_tile=26.05,
        input_neurons_per_tile=5.37,
        notes=(
            "Plně otevřený model pod Apache 2.0; Cloudflare standardní "
            "inference uvádí zero data retention a zákaz trénování na "
            "Customer Content. Licence modelu se eviduje zvlášť."
        ),
    ),
)

ALLOWED_MODELS = {spec.model_id: spec for spec in _ALLOWED_MODELS}

# Známé zakázané varianty mají vlastní vysvětlení, aby chyba nebyla
# jen obecné „není v registru“. Seznam není allowlist: i neuvedený
# model se odmítne.
BLOCKED_MODELS = {
    "@cf/black-forest-labs/flux-2-dev": (
        "FLUX.2 [dev] není v registru povolených komerčních modelů."
    ),
    "@cf/black-forest-labs/flux-2-klein-9b": (
        "FLUX.2 [klein] 9B je pod nekomerční licencí; pro prodej "
        "se nesmí použít."
    ),
    "black-forest-labs/flux.2-klein-9b": (
        "FLUX.2 [klein] 9B je pod nekomerční licencí; pro prodej "
        "se nesmí použít."
    ),
    "black-forest-labs/flux.1-dev": (
        "FLUX.1 [dev] není povolený pro komerční výrobu v registru."
    ),
    "flux": (
        "Alias flux není kanonické ID modelu a nedokládá licenci."
    ),
    "flux-2-klein-4b": (
        "Chybí přesný Cloudflare namespace modelu; alias se nepoužívá."
    ),
    "black-forest-labs/flux.2-klein-4b": (
        "Tohle není přesné Cloudflare ID povoleného modelu."
    ),
}


def require_allowed_model(model_id: str | None = None,
                          provider: str = CLOUDFLARE_PROVIDER) -> ModelSpec:
    """Vrátí spec povoleného modelu, jinak odmítne bez síťového volání.

    ``None`` znamená výchozí povolený model. Jakákoli jiná hodnota
    musí přesně odpovídat kanonickému ID v registru včetně velikosti
    písmen; normalizace aliasů by oslabila licenční evidenci.
    """
    candidate = DEFAULT_IMAGE_MODEL if model_id is None else str(model_id).strip()
    if provider != CLOUDFLARE_PROVIDER:
        raise ModelNotAllowed(
            f"Poskytovatel {provider!r} není v registru povolených modelů.")
    spec = ALLOWED_MODELS.get(candidate)
    if spec is None:
        reason = BLOCKED_MODELS.get(candidate)
        detail = f" {reason}" if reason else ""
        raise ModelNotAllowed(
            f"Model {candidate!r} není povolený pro komerční výrobu."
            f"{detail} Povolené je jen přesné ID "
            f"{DEFAULT_IMAGE_MODEL!r} z registru verze {REGISTRY_VERSION}.")
    if not spec.commercial_use:
        raise ModelNotAllowed(
            f"Model {candidate!r} nemá v registru komerční použití.")
    return spec


def validate_generation_params(spec: ModelSpec, prompt: str,
                               width: int = 1280, height: int = 1920,
                               seed: int | None = None,
                               guidance: float | None = None) -> dict:
    """Ověří parametry ještě před voláním API a vrátí normalizované hodnoty."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Prompt pro generování obrázku nesmí být prázdný.")
    submitted_prompt = prompt.strip()
    if len(submitted_prompt) > MAX_PROMPT_CHARS:
        raise ValueError(
            f"Prompt má {len(submitted_prompt)} znaků, limit je "
            f"{MAX_PROMPT_CHARS}.")

    if isinstance(width, bool) or isinstance(height, bool):
        raise TypeError("Rozměry obrázku musí být celá čísla, ne boolean.")
    if (isinstance(width, float) and not width.is_integer()) or (
            isinstance(height, float) and not height.is_integer()):
        raise ValueError(
            f"Rozměry obrázku nejsou celá čísla: {width!r}x{height!r}.")
    try:
        normalized_width = int(width)
        normalized_height = int(height)
    except (TypeError, ValueError):
        raise ValueError(
            f"Rozměry obrázku nejsou celá čísla: {width!r}x{height!r}.") from None
    if not (spec.min_width <= normalized_width <= spec.max_width
            and spec.min_height <= normalized_height <= spec.max_height):
        raise ValueError(
            f"Rozměry {normalized_width}x{normalized_height} jsou mimo "
            f"povolené meze modelu {spec.min_width}–{spec.max_width} × "
            f"{spec.min_height}–{spec.max_height} px.")
    if normalized_width * normalized_height > spec.max_pixels:
        raise ValueError(
            f"Obrázek {normalized_width}x{normalized_height} překračuje "
            f"limit {spec.max_pixels} pixelů.")

    normalized_seed = None
    if seed is not None:
        if isinstance(seed, bool):
            raise TypeError("Seed musí být celé číslo, ne boolean.")
        if isinstance(seed, float) and not seed.is_integer():
            raise ValueError(f"Seed není celé číslo: {seed!r}.")
        try:
            normalized_seed = int(seed)
        except (TypeError, ValueError):
            raise ValueError(f"Seed není celé číslo: {seed!r}.") from None
        if not 0 <= normalized_seed <= MAX_SEED:
            raise ValueError(f"Seed musí být v rozsahu 0–{MAX_SEED}.")

    normalized_guidance = None
    if guidance is not None:
        if isinstance(guidance, bool):
            raise TypeError("Guidance musí být číslo, ne boolean.")
        try:
            normalized_guidance = float(guidance)
        except (TypeError, ValueError):
            raise ValueError(f"Guidance není číslo: {guidance!r}.") from None
        if not math.isfinite(normalized_guidance) \
                or not 0 < normalized_guidance <= MAX_GUIDANCE:
            raise ValueError(
                f"Guidance musí být kladné číslo do {MAX_GUIDANCE:g}.")

    return {
        "prompt": submitted_prompt,
        "width": normalized_width,
        "height": normalized_height,
        "seed": normalized_seed,
        "guidance": normalized_guidance,
    }


def estimate_neurons(spec: ModelSpec, width: int, height: int,
                     input_tiles: float = 0) -> float:
    """Odhad neuronů podle plochy výstupu v dlaždicích 512×512.

    Cloudflare účtuje 26,05 neuronu za výstupní dlaždici; plán
    počítá poměrnou plochu, například 1280×1920 ≈ 244,22 neuronu.
    Skutečné účtování může Cloudflare zaokrouhlit jinak, proto jde
    vždy jen o odhad pro kvótu v bodu 128.
    """
    params = validate_generation_params(spec, "estimate", width, height)
    tile_area = spec.tile_size * spec.tile_size
    output_tiles = params["width"] * params["height"] / tile_area
    try:
        inputs = float(input_tiles)
    except (TypeError, ValueError):
        raise ValueError("Počet vstupních dlaždic není číslo.") from None
    if not math.isfinite(inputs) or inputs < 0:
        raise ValueError("Počet vstupních dlaždic nesmí být záporný.")
    return round(
        output_tiles * spec.output_neurons_per_tile
        + inputs * spec.input_neurons_per_tile,
        2,
    )
