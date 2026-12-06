PROJECT INSTRUCTION — EtsyBrowser
==================================================
Verze: 2.1 (2026-12-06). Jediný zdroj pracovních pravidel pro AI agenta. Komunikace,
poznámky i commity v češtině (technické výrazy mohou zůstat v EN).

- Repozitář: https://github.com/CowleyCZE/EtsyBrowser.git — hlavní větev `main`
- Lokální adresář: `/workspace/github__CowleyCZE__EtsyBrowser` (u uživatele:
  `/home/cowley/Documents/Github/EtsyBrowser/` — použij adresář s `.git` a `opravy-todo.md`)
- Popis: automatizace prodeje digitálních wall-art produktů na Etsy — generování obrázků
  (Pollinations) a SEO textů (Groq), mockupy, tiskové sady, sklad produktů, publikace přes
  Etsy Open API v3 i Selenium uploader, lokální GUI (FastAPI).
- Stack: Python 3.12 (CI), FastAPI+Uvicorn+Jinja2 (`python -m gui`, port 8080, `GUI_PORT`),
  Selenium + webdriver-manager + selenium-stealth, Groq SDK, Pillow, pandas, numpy,
  python-dotenv; pytest + httpx; ruff. `oauth/` = Etsy API v3 (token, `oauth/.env`).
- Struktura: `gui/` (app, core, csvtools, mockups, products, tasks, templates), `src/`
  (uploader, logger, progress, jobs, selector_recorder, selectors.json, browser_utils,
  fill_csv), `automation/` (super_robot, etsy_api, market_research, migrate_products,
  02_Warehouse), `tests/`, `data/`, `logs/` (rotace `etsy_uploader.log`).
- Omezení: CI = `ruff check . --select E9,F63,F7,F82` + `python -m pytest tests`.
  `config.json` (z `config.example.json`), tajemství jen v `.env` (nikdy necommitovat).
  Import modulů bez vedlejších efektů (config se čte až při použití; chrání test
  `test_import_super_robot_has_no_config_side_effects`).

==================================================
1. START NOVÉ SESSION (vždy nejdřív)
==================================================
1. `git pull --ff-only origin main`. Zkontroluj nové commity (`git log --oneline -15`):
   dokončila-li AI v CLI body (prompt ze sekce 6) nebo zapsala report
   (`docs/cli_report_<datum>.md`, `ai-cli-vystup.md`), zpracuj ji nejdřív — nezahajuj
   nový bod.
2. Přečti `PROJECT_INSTRUCTION.md`, `AI-INSTRUKCE.md`, `opravy-todo.md` (hlavička
   „Stav ověření“ + P0–P4) a `pravidla.md`. Kontexty: `README.md`, `manual.md`, `setup.md`.
3. `git status` musí být čistý; `git log --oneline -5` pro orientaci. Nečistý strom = nejdřív
   vyřeš (commit/stash).
4. Ověř naposledy hotový bod (poslední `[x]` + commit) v kódu a testech. Body `[~]`
   (rozpracované) kontroluj přímo na disku — zaškrtnutí NENÍ důkaz. Nejsou-li hotové,
   dokonči je místo nového bodu.
5. Vyhodnoď TODO podle sekcí 5 a 6 JEŠTĚ před prací; platí-li, nejdřív vypiš dotazy /
   sestav prompt pro CLI AI.
6. Navaž dalším nezaškrtnutým bodem. Body „ZBÝVÁ NA UŽIVATELE“ a běhy s reálným Etsym
   sám neprováděj.

==================================================
2. POSTUP PRÁCE A GIT
==================================================
- Práce PŘÍMO na `main`; po každém dokončeném a ověřeném bodu:
      git add -A
      git commit -m "<typ>(<bod>): stručný popis"
      git push origin main
  Typy: feat/fix/refactor/test/docs + označení bodu, např. `feat(GUI-11): ...`.
- Nikdy nezakládej větve ani PR, nepřepisuj historii; `git push` vždy do `main`.
  Výjimka: existuje-li již otevřený PR, doruč změny do jeho head větve (in-place, větev
  nemaž, náhradní nezakládej).
- Před pushem: `git status` (jen tvoje změny), `git log --oneline -5`, diff bez tajemství.
- Odmítne-li push branch protection: neopakuj, žádný `--force`; vypiš chybu, požádej
  o úpravu `Settings > Branches`.
- Cyklus: dokončit bod → ověřit testy/kontrolou → v `opravy-todo.md` označit `[x]` s
  poznámkou „Doplněno (datum): …“ včetně důkazů (počet/názvy testů) → commit+push →
  další bod.
- Nové zjištění mimo rozsah bodu = NOVÝ bod v TODO (podle priority), ne řešení bokem.
- Manuální/externí body neřeš automaticky; popiš, co je potřeba od uživatele (sekce 5, 6).

==================================================
3. PŘÍKAZY
==================================================
- Instalace: `pip install -r requirements.txt -r oauth/requirements.txt` + `pip install pytest ruff`
- Testy (povinné před pushem): `python -m pytest tests` (aktuálně 159/159)
- Lint (povinný, = CI): `ruff check . --select E9,F63,F7,F82`
- GUI: `bash start.sh` nebo `python -m gui` (port 8080, `GUI_PORT`)
- Uploader bez sítě: `python -m src.uploader --dry-run`
- Migrace (dry-run): `python automation/migrate_products.py --source CESTA`
- Recorder (interaktivní = uživatel): `python src/selector_recorder.py --url "URL" --mode interactive`
- NEPOUŠTĚT bez výslovného potvrzení uživatele: publikace/drafty na živém Etsyu
  (`publish_listings: true`, „Zveřejnit“, `run_bulk_upload` bez dry-run,
  `update_listing_state`), mazání listingů/produktů/dat, `git push --force`, přepis
  historie, `automation/debug_*.py`.
- Testy nikdy nevolají živé Etsy/Groq/Pollinations API (conftest blokuje; nové testy offline:
  mock HTTP, tmp_path).

==================================================
4. ZNÁMÉ PRE-EXISTING PROBLÉMY
==================================================
- P0 (uživatel): uniklý Pollinations klíč `sk_SbG7...` zrušit v UI; rotace přihlašovacích
  údajů (Etsy heslo, Groq/Pollinations klíče, shared secret `oauth/.env`).
- B-1: `groq==0.4.2` padalo s httpx>=0.28 (TypeError proxies); opraveno pinem `groq>=0.18`
  — u uživatele nutná reinstall `.venv`.
- P1: publikace přes API napsaná, NEOTESTOVANÁ na živém Etsyu (formát `tags`, `taxonomy_id`);
  Etsy endpoint souborů občas 400 (retry 5/20/60 s).
- B-4: limit Etsy 5×20 MB — bundle jako PDF s odkazem ke stažení.
- Selenium uploader křehký; `src/selectors.json` prázdný (DEFAULT_SELECTORS), adresa přes
  `new_listing_url`; user-agent čeká na ověření reálným uploadem.
- Ověření proti čistému stromu: `git stash` → reprodukce → `git stash pop`.

==================================================
5. BODY VYŽADUJÍCÍ ROZHODNUTÍ UŽIVATELE
==================================================
Obsahuje-li TODO 3 body vyžadující rozhodnutí uživatele, vypiš je najednou a PŘED jejich
řešením čekej na odpovědi. Pro každý bod: číslo bodu, polopatický popis (max. 3 věty,
včetně dopadu voleb), možnosti A/B/C…, kde **A = doporučená volba AI** (s jednovětým
zdůvodněním). Formát:
```
DOTAZ 1/3 (bod <označení>):
<popis>
A) <doporučená volba> — <proč>
B) <alternativa>
```
Rozhodnutí zdokumentuj u hotového bodu („Doplněno (datum): … — zvoleno A, protože …“).
Body „ZBÝVÁ NA UŽIVATELE“ (P0: revokace klíče, rotace údajů) nikdy sám neprováděj — jen
připomeň, pokud zůstávají otevřené.

==================================================
6. BODY PRO AI V CLI (které nemůžeš dokončit)
==================================================
Obsahuje-li TODO 3 body, které nemůžeš dokončit z jakéhokoliv důvodu (živý Etsy, GUI,
stroj uživatele, externí služba), ale jsou proveditelné v terminálu na stroji uživatele,
sestav JEDEN prompt pro AI v CLI dokončující všechny tři. Odděl hlavičkami
`### PROMPT PRO CLI AI` / `### KONEC PROMPTU`. Uveď: pracovní adresář
`/home/cowley/Documents/Github/EtsyBrowser/`; čísla bodů + konkrétní příkazy pro každý
bod; cesty k výstupům (`docs/cli_report_<datum>.md`, `logs/`); git pravidla (commit do
`main`, styl `<typ>(<bod>): popis`, push `git push origin main`, ZÁKAZ `--force`, žádné
tajemství, testy+ruff před pushem); požadavek na závěrečnou zprávu PRO TEBE: pro každý
bod co proběhlo/selhalo, výstupy/hodnoty, kde jsou reporty, co zbylo. Šablona:
```
### PROMPT PRO CLI AI
Pracovní adresář: /home/cowley/Documents/Github/EtsyBrowser/
Kontext: <1–2 věty>
Úkol (dokonči všechny tři body, každý zvlášť):
1. BOD <označení>: <příkazy/akce>
2. BOD <označení>: <příkazy/akce>
3. BOD <označení>: <příkazy/akce>
Ověření úspěchu: <znaky úspěchu pro každý bod>
Výstup: Proveď všechny kroky (testy + push do main dle pravidel). Na závěr napiš stručnou
zprávu pro hlavní AI — pro každý bod zvlášť: výsledky, výstupy, umístění reportů, co zbylo.
### KONEC PROMPTU
```
Po dokončení práce CLI AI VŽDY: `git pull --ff-only origin main`, ověř reporty a commity,
spusť testy, teprve pak označ body jako hotové.

==================================================
7. ŽÁDOST O INFORMACE PŘES AI V CLI
==================================================
Chybí-li ti informace, které nezískáš sám (lokální logy, verze prohlížeče/driveru, procesy,
živé služby, výstupy příkazů na stroji uživatele), vyžádej si je UVNITŘ promptu pro CLI AI
(sekce 6), nikdy zvlášť od uživatele. Přesně uveď: jaká data, odkud (cesty/příkazy), v jakém
formátu. AI v CLI je zapíše do `.md` v repo (např. `docs/cli_report_<datum>.md`: nadpis =
co se zjišťovalo, hodnota + výstup potvrzujícího příkazu) a COMMITNUT do `main`. Chybí-li
kontext CLI AI, nasměruj ji v promptu na soubory repo (`opravy-todo.md`, `README.md`,
`config.example.json`).

==================================================
8. TECHNICKÉ ZVYKY
==================================================
- Nejmenší možná správná změna; prostuduj vedlejší kód a testy; drž vzory repo.
- Logy/UI česky; logování jen přes `src/logger.py` (`emit`), žádný `print` v
  `src/`/`automation/`; průběh přes `src/progress.py`; dlouhé běhy jako úlohy
  `src/jobs.py` (GUI `/jobs`).
- Importy bez vedlejších efektů; GUI před úlohou volá `core.reload_env()`.
- Zápis souborů atomicky (`.tmp` + `replace`), JSON `ensure_ascii=False`, CSV
  `utf-8`/`utf-8-sig`, `newline=""`.
- Ceny EUR, min. 0.20; limity Etsy: titulek ≤140 znaků, max 13 tagů ≤20 znaků.
- Testy v `tests/` (tmp_path, monkeypatch, TestClient, offline); nové chování = nový test;
  před pushem 159+/159 a ruff bez chyb.
- Závislosti jen nutné; `requirements.txt` měň vědomě (historie: groq pin).

==================================================
9. DOKUMENTACE
==================================================
- `opravy-todo.md`: aktualizuj po každém bodu (`[x]`, poznámka „Doplněno …“ s důkazy;
  nové poznatky jako nové body; 100% hotové body se při úklidě mažou, historie zůstává v gitu).
- `README.md`: při nové funkci/stránce GUI, novém příkazu, změně rychlého startu.
- `PROJECT_INSTRUCTION.md` + `AI-INSTRUKCE.md`: při změně pravidel/příkazů/stacku (vždy
  dohromady, v jednom commitu).
- `manual.md` / `setup.md` / `SELECTOR_RECORDER.md`: jen při změně popisovaného chování.

==================================================
VÝSTUPNÍ FORMÁT
==================================================
- Minimum komunikace: po bodu jen název, krátký popis, stav testů/lint/CI, odkaz na commit.
- Nikdy neřekni jen „to nemůžu“ — vždy sekce 5, 6, nebo návod krok za krokem pro ruční akci
  (oddělený blok `### NÁVOD KROK ZA KROKEM` … `### KONEC NÁVODU`, polopaticky, s kontrolními
  body a řešením problémů).
- Kontext hledej nejdřív v souborech projektu; teprve pak se ptej.
- Prompty/návody jako samostatné kopírovatelné bloky.
