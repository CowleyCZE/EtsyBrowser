"""Ruční debug generování obrázku přes Pollinations (bod 92).

Klíč se čte jen z prostředí/.env (POLLINATIONS_API_KEY), nikdy není
v kódu ani se nevypisuje. Při importu se nic nespouští.
"""

import os
import sys
import time
import urllib.parse

import requests
from dotenv import load_dotenv


def main() -> int:
    load_dotenv()
    api_key = os.getenv("POLLINATIONS_API_KEY", "").strip()
    if not api_key:
        print("POLLINATIONS_API_KEY není nastaven v .env ani prostředí.",
              file=sys.stderr)
        return 1
    prompt = "A futuristic stork robot delivering a package, detailed, 8k"
    url = ("https://gen.pollinations.ai/image/"
           + urllib.parse.quote(prompt, safe=""))
    headers = {"Authorization": f"Bearer {api_key}"}
    params = {"model": "flux", "width": 1024, "height": 1024, "seed": 42}
    print("Generuji obrázek přes Pollinations.ai (Flux)…")
    start = time.time()
    try:
        response = requests.get(url, headers=headers, params=params,
                                timeout=60, verify=True)
    except requests.RequestException as exc:
        print(f"Chyba spojení: {exc}", file=sys.stderr)
        return 1
    print(f"Status Code: {response.status_code}")
    if response.status_code == 200:
        with open("pollinations_test.jpg", "wb") as f:
            f.write(response.content)
        print(f"Obrázek uložen jako 'pollinations_test.jpg' "
              f"({time.time() - start:.2f}s)")
        return 0
    print(f"Chyba: {response.text[:500]}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
