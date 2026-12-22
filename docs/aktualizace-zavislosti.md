# Aktualizace závislostí (bod 83)

Pravidlo: aktualizovat **po jedné** závislosti, po každé spustit
`python -m pytest tests` a `ruff check . --select E9,F63,F7,F82`;
při pádu vrátit předchozí verzi a zapsat důvod sem.

## Audit 12. 12. 2026 (lokálně, bez pushe)

Nainstalované verze ve venv odpovídají `requirements.txt`:

| Balíček | requirements | nainstalováno |
| --- | --- | --- |
| selenium | ==4.15.2 | 4.15.2 |
| webdriver-manager | ==4.0.1 | 4.0.1 |
| pandas | ==2.1.4 | 2.1.4 |
| pillow | ==10.1.0 | 10.1.0 |
| groq | >=0.18 | 1.7.0 |
| numpy | ==1.26.2 | 1.26.2 |
| python-dotenv | ==1.0.0 | 1.0.0 |
| requests | >=2.31 | 2.34.2 |
| fastapi | >=0.110 | 0.168.0 |
| uvicorn | >=0.27 | 0.56.0 |
| jinja2 | >=3.1 | 3.1.6 |
| python-multipart | >=0.0.9 | 0.0.34 |
| pytest | >=8 | 9.2.0 |
| httpx | >=0.27 | 0.29.0 |

`selenium-stealth` byl z requirements odstraněn záměrně (bod 60, zákaz
stealth chování); ve starém venv může ještě být nainstalovaný, kód ho
nepoužívá. Piny `selenium`, `pandas`, `pillow`, `numpy` jsou starší;
jejich povýšení dělat po jednom na počítači majitele s plnou sadou
testů a ručním proklikem GUI (bod 20), protože se dotýkají Selenium
fallbacku a zpracování obrázků. Bez tohoto ověření se piny nemění —
funkční a otestovaná kombinace má přednost před novější verzí.

## Audit 22. 12. 2026 (CI pip-audit, body 92/109)

První běh CI po ručním přidání `ci.yml` majitelem (commit 9ec6dea)
skončil chybou jen v jobu pip-audit; testy na matici i secret-scan
prošly. `pip-audit -r requirements.txt` našel:

- **pillow 10.1.0** — 68 zranitelností, oprava až v 13.0.0.
  Pillow 13 vyžaduje Python >= 3.11 a Python 3.10 je EOL od října
  2026, takže se **minimální Python zvedá na 3.11** (notebook
  majitele má 3.12, CI matice 3.11/3.12). Varianta s environment
  markery pro 3.10 by držela zranitelný Pillow na EOL Pythonu,
  proto zamítnuta.
- **fastmcp 2.14.7** — PYSEC-2026-2475 a PYSEC-2026-2476, oprava
  3.2.0. Kód `mcp_server/` je s FastMCP 3 kompatibilní bez úprav
  (ověřeno celou sadou 586 testů vč. scopes, fail-closed,
  confirm_tokenu, auditu a katalogu nástrojů); rozsah se zvedá na
  `fastmcp>=3.2,<4`.

Po povýšení (`pillow>=13,<14`, `fastmcp>=3.2,<4`) zbývá jediné
CVE-2026-137940 v Pillow 13.0.0 (ImageMath `INT32_MIN / -1`),
zatím **bez vydané opravy**. `ImageMath` se v repu nepoužívá
(grep), takže CI audit má cílenou výjimku
`--ignore-vuln CVE-2026-137940`; odstranit, jakmile vyjde opravený
Pillow. S výjimkou je `pip-audit` bez nálezů.
