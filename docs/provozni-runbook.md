# Provozní runbook (bod 73)

Stav k 22. 12. 2026. Runbook popisuje skutečné chování
kódu; zálohy databáze podrobněji řeší `docs/zalohovani-databaze.md`.
Tajemství se nikdy neopisují do logů, dokumentace, gitu ani databáze.

## Zálohy

- Databáze řídicí vrstvy: `data/manager.db` (nebo `MANAGER_DB_PATH`).
  Ruční záloha z kořene repozitáře:

  ```bash
  .venv/bin/python -c "from manager.backup import backup_database; print(backup_database())"
  ```

  Záloha vznikne v `data/backups/` přes SQLite backup API a atomický zápis.
- Automatická záloha vzniká před migrací existující databáze a před obnovou.
- Šifrovaná záloha databáze, skladu a provozních dat na Google Drive
  běží přes rclone podle `docs/cloudove-zalohy.md`: týdenní systemd
  timer, ověření vzdálené velikosti/SHA-256, retence 8 + 6 měsíčních
  kotev a test obnovy na kopii. Body 19/76 se uzavřou až po první
  skutečné záloze a testu obnovy na notebooku majitele.
- Do gitu patří jen kód a dokumentace. Databáze, zálohy, `.env`,
  `oauth/.env`, tokeny a `config.json` do repozitáře nepatří.

## Obnova databáze

1. Zastavte GUI, aby s databází nikdo nepracoval.
2. Vyberte zálohu z `data/backups/` nebo staženou z cloudu a ověřte ji:

   ```bash
   .venv/bin/python -c "from manager.backup import verify_database; print(verify_database('data/backups/NAZEV.db'))"
   ```

   `integrity` musí být `ok`.
3. Obnovte. Aktuální databáze se před přepsáním sama zálohuje:

   ```bash
   .venv/bin/python -c "from manager.backup import restore_database; print(restore_database('data/backups/NAZEV.db'))"
   ```

4. Spusťte GUI a zkontrolujte `/manager` (počty), `/manager/opportunities`
   a `/manager/analytics`.

Obnova podle tohoto postupu byla ověřena na dočasné kopii databáze
12. 12. 2026 (záloha → změna dat → obnova → původní data i bezpečnostní
záloha existují) a průběžně ji kryje `tests/test_manager_backup.py`.

## Rotace klíčů a tokenů (manuální body 14–15)

Rotaci provádí majitel; agent klíče sám nemění ani neopisuje.

1. Uniklý Pollinations klíč zneplatněte v jeho UI (bod 14). Smazání
   z repozitáře nestačí. Zkontrolujte využití/balance, je-li dostupné.
2. Vytvořte nové klíče (Pollinations, Groq) a uložte je jen do lokálního
   `.env`; staré klíče zneplatněte.
3. Etsy: změňte heslo účtu, obnovte OAuth přes `oauth/get_etsy_token.py`
   a údaje uložte jen do `oauth/.env` / `oauth/etsy_tokens.json`.
4. Ověřte stránku `/diagnostics` a test připojení na `/etsy`.
5. Výsledek bez hodnot tajemství zapište do `docs/cli_report_<datum>.md`.

Dokud body 14–15 nejsou hotové, živé generování a publikace zůstávají
blokované rozhodnutím majitele; lokální vývoj a offline testy pokračují.

## Chyby uploadu a tokenu

- **401 / vypršelý access token:** klient token obnoví z refresh tokenu
  (`oauth/etsy_tokens.json`, atomický přepis). Když refresh token chybí
  nebo vypršel, spusťte znovu `python3 oauth/get_etsy_token.py`.
- **429 / 5xx / síťová chyba:** klient opakuje nejvýše 3× s ohledem na
  `Retry-After`. Při trvajícím 429 práci zastavte, neobcházejte limity.
- **Velký digitální ZIP / timeout:** ověření po opravě timeoutu čeká na
  manuální bod 17 na schváleném draftu. Neúplný draft nepublikujte.
- **Aktivace draftu přes API:** neověřeno, čeká na manuální bod 18 a
  publikační bránu (licence + schválení majitele).
- **Selenium fallback narazí na ochranu/captchu:** zastavte ho. Žádný
  stealth, přepis user agenta ani napodobování člověka. Použijte API
  nebo ruční postup; použití fallbacku se měří v
  `logs/selenium_fallback_usage.jsonl`.
- **Selektory nefungují:** `src/selectors.json` je prázdný a používají se
  výchozí selektory. Reálné selektory vyplní majitel přes Selector
  Recorder při živém přihlášení (bod 61); zaznamenané selektory pak
  upload použije přednostně a výchozí nechá jako zálohu (bod 105).

## Pravidelná kontrola

```bash
python -m pytest tests
ruff check . --select E9,F63,F7,F82
```

Testy běží offline (conftest blokuje síť). V GUI kontrolujte
`/diagnostics` (klíče, token, upscaler, disk) a `/health` (co doplnit).
Manuální body a jejich stav eviduje `vyvoj.md`.


## Autonomie, scheduler a watchdog (body 135–142)

- Po nasazení ověř health: DB schéma v15, 249 nástrojů celkem a 242
  pro write scope, GUI `/manager/autonomy`, žádná aktivní politika a
  všechny scheduler úlohy vypnuté.
- Aktivaci politiky, zvýšení limitů a uvolnění kill switche dělá jen
  majitel v GUI. Při incidentu nejdřív zapni kill switch; audit je v
  `autonomy_decisions` a na stránce autonomie.
- Scheduler jednotky nainstaluj `bash deploy/scheduler-setup.sh`;
  timer se sám nezapne. Po schválení majitelem
  `systemctl --user enable --now etsybrowser-scheduler.timer` a
  jednotlivé úlohy zapínej v GUI.
- Drive delivery ověř na testovacím ZIPu: upload, anyone-reader odkaz,
  velikost/SHA-256, revoke přes `rclone link --unlink`. Zálohy nikdy
  nesdílej.
- Objednávky: chybějící OAuth scope je blocker, ne důvod vymýšlet data.
- Vizuální QC bez tesseractu vrací text/vodoznak `unknown`.
