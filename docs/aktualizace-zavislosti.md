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
