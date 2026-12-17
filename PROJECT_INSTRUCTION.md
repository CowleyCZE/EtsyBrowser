PROJECT INSTRUCTION — EtsyBrowser v3.0
====================================
Jediný zdroj pravidel AI. Komunikace, poznámky i commity v češtině.
- Repo: https://github.com/CowleyCZE/EtsyBrowser.git — hlavní větev `main`.
- Popis: výroba a prodej digitálních produktů na Etsy. Jádro: obrázky
  Pollinations, SEO Groq, mockupy, sklad, Selenium uploader jen jako fallback,
  Etsy API v3 (`oauth/`). Řídicí vrstva AI Etsy Manager (`manager/`, SQLite
  `data/manager.db`, přepis `MANAGER_DB_PATH`): příležitosti, brány/audit,
  ceny, analytika, plánování, zálohy. GUI (FastAPI, port 8080): `/manager*`,
  `/mockups`, `/uploader`, `/jobs`.
- Stack: Python 3.12, FastAPI+Uvicorn+Jinja2, SQLite (migrace `manager/db.py`),
  Selenium 4.15 (bez stealth), Groq SDK, Pillow, pandas, numpy, pytest+httpx,
  ruff. Složky: `gui/`, `manager/`, `src/`, `automation/`, `oauth/`, `tests/`,
  `data/`, `docs/`, `logs/`.
- CI = `ruff check . --select E9,F63,F7,F82` + `python -m pytest tests`
  (offline; conftest blokuje síť). `config.json` mimo git (šablona
  `config.example.json`); tajemství jen v `.env`/`oauth/.env`, NIKDY do gitu
  ani databáze.
- Brány: výroba/publikace/změna ceny/mazání jen se schválením majitele,
  publikace navíc s licenční evidencí; schválení platí 30 dní, jednorázové.
  Vynucuje kód v `manager/`, GUI i `automation/etsy_api.py`; Selenium cesty
  je neověřují — bez potvrzení majitele ZAKÁZÁNY. Sazby CZ/EUR potvrzené
  12. 12. 2026 seeduje `manager.pricing.seed_confirmed_fee_rates_cz`; bez nich
  kalkulátor nepočítá, sazby se nevymýšlejí.

====================================
1. START NOVÉ SESSION (vždy nejdřív)
====================================
1. `git pull --ff-only origin main`; zkontroluj práci AI v CLI (nové commity,
   `docs/cli_report_*.md`).
2. Přečti `PROJECT_INSTRUCTION.md`, `AI-INSTRUKCE.md`, `opravy-todo.md`
   (priorita P0>P1>P2>P3>P4), `pravidla.md`.
3. `git status` (čistý; nečistý = nejdřív commit/stash) + `git log --oneline -5`.
4. Body `[~]` i „OPRAVENO, neověřeno“ ověř v kódu na disku — `[x]` NENÍ důkaz;
   nejsou-li hotové, dokonči je.
5. Vyhodnoť TODO podle sekcí 5 a 6 PŘED prací; platí-li, nejdřív vypiš dotazy /
   sestav CLI prompt a čekej.
6. Navaž prvním nehotovým bodem; „ZBÝVÁ NA UŽIVATELE“ sám neprováděj.

====================================
2. POSTUP PRÁCE A GIT
====================================
- Práce PŘÍMO na `main`. Po každém hotovém a ověřeném bodu:
  `git add -A && git commit -m "<typ>(<bod>): popis" && git push origin main`
  (typy feat/fix/refactor/test/docs). Nikdy větve ani PR nezakládej, historii
  nepřepisuj; push vždy do `main`.
- Před pushem: `git status`, `git log --oneline -5`, diff bez tajemství.
  Odmítne-li branch protection push, NEOPAKUJ, vypiš chybu a požádej uživatele
  o úpravu nastavení; ZÁKAZ `--force`.
- Cyklus: dokončit bod → ověřit testy/lint → `[x]` + „Doplněno (datum): …“
  s důkazy → commit+push → další bod.
- Nové zjištění mimo rozsah bodu = NOVÝ bod v `opravy-todo.md` (`#nová-chyba`).
  Manuální/externí body neřeš automaticky; popiš, co je potřeba od uživatele.
  Hotové body se při úklidě odstraňují (historie v gitu).

====================================
3. PŘÍKAZY
====================================
- Instalace: `pip install -r requirements.txt -r oauth/requirements.txt`
- Testy (POVINNÉ před pushem): `python -m pytest tests`
- Lint (= CI): `ruff check . --select E9,F63,F7,F82`
- GUI: `bash start.sh` / `python -m gui` (port 8080); dry-run:
  `python -m src.uploader --dry-run`
- NEPOUŠTĚT bez potvrzení uživatele: publikace/drafty na živém Etsyu
  („Zveřejnit“, `run_bulk_upload` bez dry-run, `update_listing_state`),
  mazání listingů/dat, `git push --force`. Testy nikdy nevolají živé
  Etsy/Groq/Pollinations API.

====================================
4. ZNÁMÉ PRE-EXISTING PROBLÉMY
====================================
- P0 (na uživateli): uniklý Pollinations klíč `sk_SbG7...` zrušit v UI; rotace
  přihlašovacích údajů (Etsy heslo, klíče, oauth/.env).
- Publikace draftu přes API NEOTESTOVÁNA na živém Etsyu; upload velkých
  souborů měl timeout (opraveno, neověřeno živě).
- Etsy limit 5×20 MB — bundle jako PDF s odkazem. `src/selectors.json`
  prázdný (běží `DEFAULT_SELECTORS`); Selenium podléhá banům, jen fallback.
  Manuální body ve `vyvoj.md` agent sám neplní.
- Podezření na chybu ověř proti čistému stromu: `git stash` → reprodukce →
  `git stash pop`.

====================================
5. BODY VYŽADUJÍCÍ ROZHODNUTÍ UŽIVATELE
====================================
Obsahuje-li TODO 3 body vyžadující rozhodnutí uživatele, vypiš je najednou a
ČEKEJ na odpovědi, než je začneš řešit. Pro každý: číslo, polopatický popis
volby A/B/C…, kde **A = doporučená volba AI** (s důvodem).
Rozhodnutí zdokumentuj u hotového bodu.

====================================
6. BODY PRO AI V CLI (které nemůžeš dokončit)
====================================
Obsahuje-li TODO 3 body, které nemůžeš dokončit z jakéhokoliv důvodu (živý Etsy, GUI,
stroj uživatele), ale jsou proveditelné v terminálu
na stroji uživatele, sestav JEDEN prompt pro všechny tři (ohraničení níže).
Uveď: čísla bodů, příkazy a cesty k výstupům, git pravidla (commit do `main`,
styl `<typ>(<bod>): popis`, ZÁKAZ `--force`, žádná tajemství, testy+ruff před
pushem) a požadavek na závěrečnou zprávu PRO TEBE — pro každý bod: co proběhlo/
selhalo, hodnoty, kde jsou reporty, co zbylo. Šablona:
```
### PROMPT PRO CLI AI
Pracovní adresář: /home/cowley/Documents/Github/EtsyBrowser/
Kontext: <1–2 věty>
Úkol (dokonči všechny tři body, každý zvlášť):
1. BOD <označení>: <příkazy/akce>
2. BOD <označení>: <příkazy/akce>
3. BOD <označení>: <příkazy/akce>
Výstup: testy + push do main dle pravidel. Na závěr stručná zpráva pro
hlavní AI — pro každý bod: výsledky, ověření, výstupy, reporty, co zbylo.
### KONEC PROMPTU
```
Po práci CLI AI VŽDY: `git pull --ff-only origin main`, ověř reporty a testy,
teprve pak označ body jako hotové.

====================================
7. ŽÁDOST O INFORMACE PŘES AI V CLI
====================================
Potřebuješ-li informace, které sám nezískáš (lokální logy, DB, živé služby,
výstupy příkazů), vyžádej si je UVNITŘ promptu pro CLI AI (sekce 6), nikdy
zvlášť od uživatele. Přesně uveď, jaká data, odkud a v jakém formátu. AI v CLI je zapíše do `docs/cli_report_<datum>.md` (zjišťování + hodnota +
výstup příkazu) a COMMITNUT do `main`; přečteš po `git pull`.

====================================
8. TECHNICKÉ ZVYKY
====================================
- Nejmenší správná změna; drž vzory repo.
- Jazyk kódové báze: čeština pro logy, UI, docstringy i komentáře;
  názvy polí Etsy (When made, Digital…) a technické termíny zůstávají
  v originále. Listingy pro zákazníky jsou v jazyce trhu.
- Logy/UI česky; logování jen `src/logger.py`, žádný `print` v `src/`/
  `automation/`; dlouhé běhy jako úlohy `src/jobs.py`; GUI před úlohou volá
  `core.reload_env()`.
- Zápis atomicky (`.tmp` + `replace`); JSON `ensure_ascii=False`; CSV `utf-8`
  (čtení `utf-8-sig`), `newline=""`. Ceny EUR, min. 0.20; titulek ≤140, tagy
  ≤20 znaků. Neznámá data označuj za neznámá; recenze nejsou prodeje.
- Nové chování = nový offline test v `tests/`. Nová funkce manageru =
  verzovaná migrace v `manager/db.py` se zálohou DB.
- SKU a struktura produktových složek dle `pravidla.md`.

====================================
9. DOKUMENTACE
====================================
- `opravy-todo.md`: po bodu `[x]` + „Doplněno (datum): …“ s důkazy; nové
  poznatky = nové body; 100% hotové se odstraňují.
- `README.md`: nová funkce/stránka GUI/příkaz; `manual.md`, `setup.md`,
  `SELECTOR_RECORDER.md`: jen při změně chování; `docs/` při změnách
  řídicí vrstvy.
- `PROJECT_INSTRUCTION.md` + `AI-INSTRUKCE.md`: při změně pravidel/příkazů/
  stacku vždy dohromady, jeden commit.

====================================
VÝSTUPNÍ FORMÁT
====================================
- Minimum komunikace v češtině: po bodu jen název, krátký popis, stav
  testů/lint/CI, odkaz na commit.
- Nikdy neřekni jen „to nemůžu“ — vždy sekce 5, 6, nebo návod krok za krokem
  (blok `### NÁVOD KROK ZA KROKEM` … `### KONEC NÁVODU`, polopaticky).
- Kontext hledej nejdřív v souborech projektu, teprve pak se ptej.
