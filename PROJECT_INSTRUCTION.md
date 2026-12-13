PROJECT INSTRUCTION — EtsyBrowser v2.1
==================================================
Jediný zdroj pravidel AI; komunikace a commity v češtině.
- Repo: https://github.com/CowleyCZE/EtsyBrowser.git — hlavní větev `main`
- Adresář: adresář s `.git` a `opravy-todo.md` — sandbox
  `/workspace/github__CowleyCZE__EtsyBrowser`, uživatel
  `/home/cowley/Documents/Github/EtsyBrowser/`.
- Popis: EtsyBrowser (výkonné jádro: obrázky Pollinations, SEO Groq, mockupy,
  sklad, Etsy API v3, GUI) + řídicí vrstva AI Etsy Manager (`manager/`, lokální
  SQLite `data/manager.db`, přepis cesty `MANAGER_DB_PATH`): příležitosti a
  skórování, schvalovací brány/audit, ceny a náklady, analytika, experimenty,
  sezónní/marketingový plán, checklisty typů produktů, lokalizace, verze
  listingů, zálohy. GUI stránky řídicí vrstvy: `/manager`,
  `/manager/opportunities`, `/manager/analytics`, `/manager/monitoring`
  (přehledové; zápisy přes funkce `manager/`; import skladu a výzkumů
  tlačítkem na `/manager`, `POST /manager/import`).
- Stack: Python 3.12, FastAPI+Uvicorn+Jinja2 (`python -m gui`, port 8080),
  SQLite (stdlib, verzované migrace v `manager/db.py`), Selenium jen jako
  omezený fallback bez stealth (měřené využití, `src/fallback_log.py`),
  Groq SDK, Pillow, pandas, numpy, pytest+httpx, ruff; `oauth/` = Etsy API v3
  (`oauth/.env`). Struktura: `gui/`, `manager/`, `src/`, `automation/`,
  `tests/`, `data/`, `docs/`, `logs/`.
- Omezení: CI = `ruff check . --select E9,F63,F7,F82` + `python -m pytest tests`
  (offline, conftest blokuje síť); `config.json` lokálně mimo git
  (z config.example.json); tajemství jen v `.env`/`oauth/.env`, nikdy do gitu
  ani databáze. Brány: výroba/publikace/cena/mazání jen se schválením majitele,
  publikace navíc s úplnou licenční evidencí; schválení platí 30 dní a je
  jednorázové. Kód brány vynucuje ve funkcích `manager/`, v GUI i v přímých
  API cestách `automation/etsy_api.py` (aktivace/mazání draftu/změna ceny/
  draft evidovaného produktu; neevidované s varováním, nečitelná DB
  blokuje); Selenium cesty mimo GUI bránu technicky neověřují a bez
  potvrzení majitele jsou zakázané. Sazby CZ/EUR potvrzené majitelem
  12. 12. 2026 seeduje `manager.pricing.seed_confirmed_fee_rates_cz`; bez
  potvrzených sazeb kalkulátor nepočítá. Dokumentace: `docs/datovy-slovnik.md`,
  `docs/provozni-runbook.md`, `docs/changelog-systemu.md`.

==================================================
1. START NOVÉ SESSION (vždy nejdřív)
==================================================
1. `git pull --ff-only origin main`; práci/reporty AI v CLI (`ai-cli-vystup.md`)
   zpracuj nejdřív.
2. Přečti `PROJECT_INSTRUCTION.md`, `AI-INSTRUKCE.md`, `opravy-todo.md` (P0–P4), `pravidla.md`.
3. `git status` čistý; `git log --oneline -5`. Nečistý strom = nejdřív řeš (commit/stash).
4. Ověř naposledy hotový bod v kódu a testech; body `[~]` kontroluj na disku
   (zaškrtnutí NENÍ důkaz); nejsou-li hotové, dokonči je.
5. Vyhodnoť TODO podle sekcí 5 a 6 před prací; platí-li, nejdřív vypiš dotazy /
   sestav CLI prompt.
6. Navaž dalším nezaškrtnutým bodem; body „ZBÝVÁ NA UŽIVATELE" sám neprováděj.

==================================================
2. POSTUP PRÁCE A GIT
==================================================
- Práce PŘÍMO na `main`; po každém hotovém a ověřeném bodu:
      git add -A && git commit -m "<typ>(<bod>): stručný popis" && git push origin main
  Typy: feat/fix/refactor/test/docs + označení bodu, např. `feat(GUI-11): ...`.
- Nikdy větve/PR nezakládej, historii nepřepisuj (žádný vynucený push); push vždy do
  `main`. Existuje-li otevřený PR, doruč změny do jeho head větve (nemaž ji).
- Před pushem: `git status`, `git log --oneline -5`, diff bez tajemství; odmítne-li
  branch protection push, neopakuj, vypiš chybu, požádej o úpravu `Settings > Branches`.
- Cyklus: dokončit → ověřit testy → `[x]` + „Doplněno (datum): …" s důkazy →
  commit+push → další bod.
- Nové zjištění mimo rozsah bodu = NOVÝ bod v TODO. Manuální/externí body neřeš
  automaticky; popiš, co je potřeba od uživatele.

==================================================
3. PŘÍKAZY
==================================================
- Instalace: `pip install -r requirements.txt -r oauth/requirements.txt` (+ pytest, ruff)
- Testy (povinné před pushem): `python -m pytest tests`
- Lint (= CI): `ruff check . --select E9,F63,F7,F82`
- GUI: `bash start.sh` / `python -m gui`; dry-run: `python -m src.uploader --dry-run`
- NEPOUŠTĚT bez potvrzení uživatele: publikace/drafty na živém Etsyu (`publish_listings:
  true`, „Zveřejnit", `run_bulk_upload` bez dry-run, `update_listing_state`), mazání
  dat, vynucený push, přepis historie.
- Testy nikdy nevolají živé Etsy/Groq/Pollinations API (conftest blokuje).

==================================================
4. ZNÁMÉ PRE-EXISTING PROBLÉMY
==================================================
- P0 (uživatel): uniklý Pollinations klíč `sk_SbG7...` zrušit; rotace přihlašovacích
  údajů (Etsy heslo, Groq/Pollinations klíče, `oauth/.env`).
- B-1: opraveno pinem `groq>=0.18` (groq 0.4.2 padal s httpx>=0.28); u uživatele
  reinstall `.venv`.
- P1: publikace přes API NEOTESTOVÁNA na živém Etsyu; endpoint souborů občas 400
  (retry). B-4: limit Etsy 5×20 MB — bundle jako PDF s odkazem.
- Selenium jen fallback bez stealth, využití se měří; `src/selectors.json`
  prázdný (DEFAULT_SELECTORS), reálné selektory čekají na majitele (bod 61).
- Manuální body ve `vyvoj.md` (klíče/rotace, oprávnění API, živá ověření,
  inventář lokálního skladu, licence, lokalizace) agent sám neplní.
- Ověření proti čistému stromu: `git stash` → reprodukce → `git stash pop`.

==================================================
5. BODY VYŽADUJÍCÍ ROZHODNUTÍ UŽIVATELE
==================================================
Obsahuje-li TODO 3 body vyžadující rozhodnutí uživatele, vypiš je najednou a čekej na
odpovědi, než je začneš řešit. Pro každý bod: číslo, polopatický popis (max. 3 věty),
možnosti A/B/C…, kde **A = doporučená volba AI** (s krátkým zdůvodněním).
Rozhodnutí zdokumentuj u hotového bodu.

==================================================
6. BODY PRO AI V CLI (které nemůžeš dokončit)
==================================================
Obsahuje-li TODO 3 body, které nemůžeš dokončit z jakéhokoliv důvodu (živý Etsy, GUI,
stroj uživatele, externí služba), ale jsou proveditelné v terminálu na stroji uživatele,
sestav JEDEN prompt dokončující všechny tři (hlavičky `### PROMPT PRO CLI AI` /
`### KONEC PROMPTU`). Uveď adresář, čísla bodů + příkazy, cesty výstupů, git pravidla
(commit do `main`, styl `<typ>(<bod>): popis`, ZÁKAZ vynuceného pushování, žádná
tajemství, testy+ruff před pushem) a požadavek na závěrečnou zprávu PRO TEBE (pro každý
bod: co proběhlo/selhalo, výstupy, umístění reportů, co zbylo). Šablona:
```
### PROMPT PRO CLI AI
Pracovní adresář: /home/cowley/Documents/Github/EtsyBrowser/
Kontext: <1–2 věty>
Úkol (dokonči všechny tři body, každý zvlášť):
1. BOD <označení>: <příkazy/akce>
2. BOD <označení>: <příkazy/akce>
3. BOD <označení>: <příkazy/akce>
Ověření úspěchu: <znaky úspěchu pro každý bod>
Výstup: Proveď všechny kroky (testy + push do main dle pravidel). Na závěr stručná
zpráva pro hlavní AI — pro každý bod: výsledky, výstupy, reporty, co zbylo.
### KONEC PROMPTU
```
Po práci CLI AI VŽDY: `git pull --ff-only origin main`, ověř reporty/commity/testy,
teprve pak označ body jako hotové.

==================================================
7. ŽÁDOST O INFORMACE PŘES AI V CLI
==================================================
Chybí-li ti informace, které nezískáš sám (lokální logy, verze prohlížeče, živé
služby), vyžádej si je UVNITŘ promptu pro CLI AI (sekce 6), nikdy zvlášť od uživatele.
Přesně uveď, jaká data, odkud a v jakém formátu; AI v CLI je zapíše do `.md` v repo
(`docs/cli_report_<datum>.md`: co se zjišťovalo + hodnota + výstup příkazu) a COMMITNUT
do `main`. Kontext CLI AI nasměřuj na soubory repo.

==================================================
8. TECHNICKÉ ZVYKY
==================================================
- Nejmenší možná správná změna; prostuduj vedlejší kód/testy; drž vzory repo.
- Logy/UI česky; logování jen přes `src/logger.py`, žádný `print` v `src/`/`automation/`;
  průběh přes `src/progress.py`; dlouhé běhy jako úlohy `src/jobs.py`.
- Importy bez vedlejších efektů; GUI před úlohou volá `core.reload_env()`.
- Zápis atomicky (`.tmp` + `replace`), JSON `ensure_ascii=False`, CSV `utf-8` (čtení
  `utf-8-sig`), `newline=""`. Ceny EUR, min. 0.20; titulek ≤140, tagy ≤20 znaků.
- Testy v `tests/` (tmp_path, monkeypatch, TestClient, offline); nové chování = nový test.


==================================================
9. DOKUMENTACE
==================================================
- `opravy-todo.md`: po každém bodu `[x]` + poznámka „Doplněno …" s důkazy; nové poznatky
  = nové body; 100% hotové body se při úklidě mažou.
- `README.md`: při nové funkci/stránce GUI, příkazu; `manual.md`/`setup.md`/
  `SELECTOR_RECORDER.md`: jen při změně chování.
- `PROJECT_INSTRUCTION.md` + `AI-INSTRUKCE.md`: při změně pravidel/příkazů/stacku
  (dohromady, jeden commit).

==================================================
VÝSTUPNÍ FORMÁT
==================================================
- Minimum komunikace: po bodu jen název, krátký popis, stav testů/lint/CI, odkaz na commit.
- Nikdy neřekni jen „to nemůžu" — vždy sekce 5, 6, nebo návod krok za krokem (blok
  `### NÁVOD KROK ZA KROKEM` … `### KONEC NÁVODU`, polopaticky, s kontrolními body
  a řešením problémů).
- Kontext hledej nejdřív v souborech projektu; teprve pak se ptej.
- Prompty/návody jako samostatné kopírovatelné bloky.
