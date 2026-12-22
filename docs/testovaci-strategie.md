# Testovací strategie řídicí vrstvy (bod 62) a baseline (bod 68)

## Zásady

- Všechny testy běží **offline**. `tests/conftest.py` blokuje síť
  (`socket.create_connection`, `socket.socket.connect`,
  `socket.socket.connect_ex` i DNS přes `socket.getaddrinfo` vyhodí
  `OSError`)
  a navíc nahrazuje `EtsyMarketClient.from_env`, aby ani klíč v `.env`
  nespustil živé volání. Živé Etsy/Groq/Pollinations API se v testech
  nikdy nevolá.
- Databáze a soubory jen v `tmp_path`; prostředí přes `monkeypatch`;
  GUI přes FastAPI `TestClient` (v procesu, bez serveru a sítě).
- Mocky jen na hranicích (Etsy API klient, generování); logika řídicí
  vrstvy se testuje skutečná nad dočasnou SQLite databází.
- Každá brána (výroba, publikace, cena, mazání) má test, že bez
  schválení majitele akci odmítne a stav nemění.
- Importy a převody mají test idempotence: opakování nevytvoří
  duplicity (produkty, objednávky, návštěvnost, úlohy výroby, sazby).
- Migrace se testují od v1 po aktuální verzi včetně zálohy před
  migrací a zachování dat; záloha/obnova na kopii databáze.
- Bezpečnost: schéma bez polí pro tajemství a sken sledovaných
  souborů na vzory klíčů (`tests/test_manager_acceptance.py`).
- Akceptační tok výzkum → skóre → schválení → výroba → draft (mock)
  → měření pokrývá `tests/test_manager_acceptance.py`.

## Příkazy

```bash
python -m pytest tests
ruff check . --select E9,F63,F7,F82
```

## Baseline a vývoj počtu testů (bod 68)

Baseline před Etapou 1 byla zaznamenána při zahájení autonomního
vývoje 12. 12. 2026; další řádky jsou stavy po jednotlivých dávkách
(počty z reportů dávek, vždy celá sada, ruff čistý, 1 existující
StarletteDeprecationWarning):

| Stav | Testů | Poznámka |
|---|---:|---|
| Baseline před dávkou 8–22 | 199 | známé pády žádné |
| Po bodech 8, 10–12, 21, 22 | 205 | schéma a migrace |
| Po Etapě 1 (23–28) | 217 | importy, GUI, zálohy |
| Po Etapě 2 (29–36) | 227 | Opportunity Engine |
| Po Etapě 3 (38–41) | 235 | kalkulace a brána ceny |
| Po bodech 37, 42–46 | 243 | sazby CZ, analytika |
| Po Etapách 5–7 (lokálně) | 259 | plánování, typy produktů, publikace |
| Po bodech 62–68 (lokálně) | 263 | akceptační a bezpečnostní testy |
| Po opravách z kontroly 12. 12. 2026 (lokálně) | 325 | collect-only celého lokálního stromu; denylist cloud exportu, MANAGER_DB_PATH, monitoring, brány v GUI, single dry-run |
| Po vylepšeních 1–10 (lokálně) | 340 | schválení v GUI, expirace/spotřebování, brány v automation/, CSV import, migrace v7, CSRF, token v monitoringu |
| Po bodech 104–109 (lokálně, 22. 12. 2026) | 565 | diagnostika/monitoring, selektory, serverová validace GUI, datová odolnost, limity, konfigurace; CI matice čeká na ruční ci.yml |
