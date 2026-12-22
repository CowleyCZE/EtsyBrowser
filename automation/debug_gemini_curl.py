"""Ruční debug dotaz na geminigen.ai (bod 92).

Klíč se čte jen z prostředí/.env (GEMINI_GEN_API_KEY), nikdy není
v kódu. Při importu se nic nespouští; TLS ověření zůstává zapnuté.
Pozor: původní klíč z tohoto souboru unikl do historie gitu a musí
být zneplatněn majitelem (bod 91) — nový klíč sem nikdy nepište.
"""

import json
import os
import sys

import requests
from dotenv import load_dotenv

URL = "https://api.geminigen.ai/uapi/v1/generate_image"
MODELS = [
    "stable-diffusion-v1-5",
    "stable-diffusion-v2-1",
    "dreamshaper",
    "anything-v5",
    "absolute-reality",
    "v1",
    "standard",
]


def main() -> int:
    load_dotenv()
    api_key = os.getenv("GEMINI_GEN_API_KEY", "").strip()
    if not api_key:
        print("GEMINI_GEN_API_KEY není nastaven v .env ani prostředí.",
              file=sys.stderr)
        return 1
    headers = {"x-api-key": api_key, "Content-Type": "application/json"}
    for model in MODELS:
        payload = {"prompt": "a stork delivering a package", "model": model}
        try:
            response = requests.post(
                URL, headers=headers, data=json.dumps(payload),
                timeout=60, verify=True)
        except requests.RequestException as exc:
            print(f"{model}: chyba spojení: {exc}")
            continue
        print(f"{model}: HTTP {response.status_code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
