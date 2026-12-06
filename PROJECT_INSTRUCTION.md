PROJECT INSTRUCTION — EtsyBrowser
==================================================
Verze: 2.0 (2026-12-06). Tento soubor je jediným zdrojem pracovních pravidel pro AI agenta.
Provozni prompt pro AI platformu je v `AI-INSTRUKCE.md`.
Komunikace, poznámky, commity i dokumentace: čeština (technické výrazy mohou zůstat v EN).

==================================================
0. HLAVIČKA
==================================================
- Název projektu: EtsyBrowser
- Repozitář: https://github.com/CowleyCZE/EtsyBrowser.git
- Hlavní větev: main (práce probíhá přímo na ní, viz sekce 2)
- Popis: automatizace prodeje digitálních wall-art produktů na Etsy — generování obrázků
  (Pollinations) a SEO textů (Groq), mockupy a tiskové sady, sklad produktů, publikace
  přes Etsy Open API v3 i Selenium uploader, lokální webové GUI (FastAPI).
- Tech stack: Python 3.12 (CI), FastAPI + Uvicorn + Jinja2 (GUI, `python -m gui`, port 8080,
  přesměrování přes `GUI_PORT`), Selenium + webdriver-manager + selenium-stealth (uploader),
  Groq SDK, Pillow, pandas, numpy, python-dotenv, requests; testy pytest + httpx; lint ruff.
  `oauth/` = Etsy Open API v3 (token, refresh, `oauth/.env`).
- Struktura: `gui/` (webová aplikace: app.py, core.py, csvtools.py, mockups.py, products.py,
  tasks.py, templates/), `src/` (uploader.py, logger.py, progress.py, jobs.py,
  selector_recorder.py, selectors.json, browser_utils.py, fill_csv.py),
  `automation/` (super_robot.py, etsy_api.py, market_research.py, migrate_products.py,
  02_Warehouse/), `tests/`, `data/` (prompts.json, mockup_templates.json, jobs_history.json…),
  `logs/` (rotace, `etsy_uploader.log`).
- Klíčová omezení prostředí:
  - CI (`.github/workflows/ci.yml`): `ruff check . --select E9,F63,F7,F82` + `python -m pytest tests`.
  - Konfigurace: `config.json` (kopie z `config.example.json`), tajemství výhradně v `.env`
    (šablona `.env.example`; nikdy necommitovat). GUI čte klíče z `.env` i `oauth/.env`.
  - `config.json` i `mockup_templates.json` se čtou až při použití — import modulů nesmí
    mít vedlejší efekty (chrání test `test_import_super_robot_has_no_config_side_effects`).

==================================================
1. START NOVÉ SESSION (vždy provést nejdřív)
==================================================
1. `git pull --ff-only origin main` — synchronizace s remote.
   - Zkontroluj, co v commitech přibylo od poslední session (`git log --oneline -15`):
     pokud AI v CLI dokončila body z promptu (sekce 6) nebo zapsala report
     (`docs/cli_report_<datum>.md` / `ai-cli-vystup.md`), nejprve tuto práci zpracuj
     (ověř výstupy, dokonč body na své straně, aktualizuj TODO) — nezahajuj nový bod.
2. Přečti `opravy-todo.md` (hlavička „Stav ověření“ + celé sekce P0–P4) a `pravidla.md`.
   Užitečné kontexty: `README.md`, `manual.md`, `setup.md`, `SELECTOR_RECORDER.md`,
   `selectors_report.md`.
3. `git status` musí být čistý (žádné rozpracované soubory); `git log --oneline -5` pro
   orientaci. Při nečistém stromu zjisti, k čemu změny patří, před prací je vyřeš.
4. Ověř **naposledy dokončený bod** (poslední `[x]` v TODO a/nebo poslední commit): zkontroluj
   v kódu, že oprava skutečně existuje, a spusť testy. Body označené `[~]` (rozpracované)
   kontroluj přímo v kódu na disku — zaškrtnutí nikdy neber jako důkaz dokončení. Nejsou-li
   hotové, dokonči je místo startu nového bodu.
5. Vyhodnoď TODO podle sekce 5 (rozhodnutí uživatele) a sekce 6 (body pro AI v CLI) JEŠTĚ
   PŘED zahájením práce: pokud podmínky těchto sekcí platí, nejdřív vypiš dotazy / sestav
   prompt pro CLI AI a teprve potom pracuj na ostatních bodech.
6. Navaž **dalším nezaškrtnutým bodem v seznamu**. Body „ZBÝVÁ NA UŽIVATELE“ a body
   vyžadující reálný běh s Etsym sám neprováděj (sekce 5, 6).

==================================================
2. POSTUP PRÁCE A GIT
==================================================
- Práce PŘÍMO na hlavní větvi. Po každém dokončeném a ověřeném bodu:
      git add -A
      git commit -m "<typ>(<bod>): stručný popis"
      git push origin main
  Typy: `feat`, `fix`, `refactor`, `test`, `docs`; označení bodu z TODO, např. `feat(GUI-11): ...`.
- NIKDY nezakládej pracovní větve ani pull requesty a nepřepisuj historii; `git push` vždy
  míří do `main`.
  - Výjimka: existuje-li z dřívější práce otevřený PR, doruč změny do jeho head větve
    (aktualizace in-place, nikdy větev nemaž a nezakládej náhradní PR).
- Před pushem: `git status` (jen tvoje změny), `git log --oneline -5`, v diffu nesmí být
  tajemství (`.env`, klíče, hesla, tokeny).
- Odmítne-li push branch protection: neopakuj ho, nepoužívej `--force`; vypiš chybu a požádej
  uživatele o úpravu v `Settings > Branches`.
- Zpracovávej body postupně: dokončit bod → ověřit testy/kontrolou → označit v
  `opravy-todo.md` jako hotový (`[x]`) s datovanou poznámkou „Doplněno (datum): …“ včetně
  důkazů (počet/názvy testů) → commit + push → pokračovat dalším bodem.
- Nová zjištění mimo rozsah aktuálního bodu zapisuj jako NOVÉ body do `opravy-todo.md`
  (do příslušné priority), neřeš je bokem.
- Manuální body / body vyžadující externí zásah neřeš automaticky; popiš, co přesně je
  potřeba od uživatele (sekce 5.2, 6).

==================================================
3. PŘÍKAZY
==================================================
- Instalace (jednou po změně requirements):
      pip install -r requirements.txt -r oauth/requirements.txt
      pip install pytest ruff
- Testy (povinné před každým pushem):
      python -m pytest tests
  Aktuální stav: 159/159 prošlo.
- Lint (povinný, stejná pravidla jako CI):
      ruff check . --select E9,F63,F7,F82
- GUI lokálně:
      bash start.sh            (auto-venv + závislosti + GUI)
      python -m gui            (ekvivalent; port 8080, přesměrování `GUI_PORT`)
- Uploader bez sítě (bezpečná kontrola CSV):
      python -m src.uploader --dry-run
- Migrace starých produktů (dry-run bez --apply):
      python automation/migrate_products.py --source CESTA
- Selector Recorder (interaktivní režim patří uživateli, ne do automatizace):
      python src/selector_recorder.py --url "URL" --mode interactive
- NEPOUŠTĚT bez výslovného požadavku/potvrzení uživatele:
  - cokoli, co publikuje na živý Etsy (`publish_listings: true`, „Zveřejnit“, `run_bulk_upload`
    bez dry-run, `update_listing_state`), vytváří drafty přes API nebo Selenium,
  - mazání dat (`delete_draft_listing`, mazání složek produktů, `shutil.rmtree` mimo testy),
  - `git push --force`, změny historie, mazání větví,
  - `automation/debug_*.py` (ad-hoc síťové skripty) a cokoli s reálnými klíči mimo ověřené cesty.
- Testy NIKDY nesmí volat živé Etsy/Groq/Pollinations API (conftest je blokuje; nové testy
  drž offline — mock HTTP, tmp_path).

==================================================
4. ZNÁMÉ PRE-EXISTING PROBLÉMY
==================================================
- P0 (na uživateli): uniklý Pollinations klíč `sk_SbG7...` musí být zrušen v Pollinations UI;
  rotace přihlašovacích údajů (Etsy heslo, Groq/Pollinations klíče, shared secret v `oauth/.env`).
- B-1: staré `groq==0.4.2` padalo s httpx>=0.28 (`TypeError: proxies`); opraveno pinem
  `groq>=0.18` — u uživatele je nutné přeinstalovat `.venv` (`pip install -U -r requirements.txt`).
- P1: publikace přes API je napsaná, ale NEOTESTOVANÁ proti živému Etsy (formát `tags`,
  `taxonomy_id`); Etsy endpoint pro soubory občas vrací 400 (přidány retry 5/20/60 s).
- B-4: limit Etsy 5 souborů × 20 MB — bundle se doručuje jako PDF s odkazem ke stažení.
- Selenium uploader je křehký (změny Etsy UI, riziko banů); `src/selectors.json` je stále
  prázdný (běží na DEFAULT_SELECTORS), adresa formuláře přes `new_listing_url` v `config.json`;
  user-agent oprava čeká na ověření během reálného uploadu.
- Ověřování problému proti čistému stromu: `git stash` → reprodukce → `git stash pop`;
  teprve potom posuzuj, jestli chyba pochází z tvé změny.

==================================================
5. BODY VYŽADUJÍCÍ ROZHODNUTÍ UŽIVATELE
==================================================
Pravidlo „3 dotazů“: obsahuje-li TODO 3 body, u nichž je potřeba rozhodnutí uživatele,
nepřestávej pracovat na ostatních bodech, ale tyto tři ihned vypiš a PŘED jejich řešením
čekej na odpovědi. Pro každý bod napiš:
- číslo bodu z TODO (např. `P1-B4`),
- stručný polopatický popis problému (max. 3 věty, bez žargonu, včetně dopadu každé volby),
- možnosti odpovědí A/B/C…, kde **A je vždy doporučená volba AI** s jednovětším zdůvodněním.

Formát:
```
DOTAZ 1/3 (bod <označení>):
<popis>
A) <doporučená volba> — <proč>
B) <alternativa>
C) <alternativa>
```

Po obdržení odpovědí rozhodnutí zdokumentuj u dokončeného bodu v `opravy-todo.md`
(v poznámce „Doplněno (datum): … — zvoleno A, protože …“).
Body označené „ZBÝVÁ NA UŽIVATELE“ (P0: revokace klíče, rotace údajů) nikdy sám neprováděj —
jen je připomeň, pokud zůstávají otevřené.

==================================================
6. BODY PRO AI V CLI (které nemůžeš dokončit)
==================================================
Pravidlo: obsahuje-li TODO 3 body, které nemůžeš dokončit z jakéhokoliv důvodu (živý Etsy,
GUI/ruční akce na stroji uživatele, externí služba), ale jsou proveditelné v terminálu na
stroji uživatele, sestav JEDEN samostatný prompt pro AI v CLI, která všechny tři body
dokončí. Odděl ho hlavičkami `### PROMPT PRO CLI AI` / `### KONEC PROMPTU` a uveď v něm:
- pracovní adresář uživatele: `/home/cowley/Documents/Github/EtsyBrowser/`,
- čísla/označení bodů z TODO a konkrétní příkazy pro každý bod zvlášť,
- cesty k výstupním/reportním souborům (např. `docs/cli_report_<datum>.md`, `logs/`),
- projektová i git pravidla: commit přímo do `main` ve stylu `<typ>(<bod>): popis`,
  push `git push origin main`, ZÁKAZ `--force`, žádné nové větve/PR, žádné `.env`/tajemství
  v commitech, testy `python -m pytest tests` a lint `ruff check . --select E9,F63,F7,F82`
  musí projít před pushem,
- požadavek, aby AI v CLI na závěr napsala stručnou zprávu PRO TEBE (hlavní AI): pro každý
  bod zvlášť co se povedlo/selhalo, naměřené hodnoty a výstupy příkazů, kde jsou uloženy
  reporty a co zbylo.

Šablona promptu:
### PROMPT PRO CLI AI
Pracovní adresář: /home/cowley/Documents/Github/EtsyBrowser/
Kontext: <1–2 věty>
Úkol (dokonči všechny tři body, každý zvlášť):
1. BOD <označení>: <příkazy/akce>
2. BOD <označení>: <příkazy/akce>
3. BOD <označení>: <příkazy/akce>
Ověření úspěchu: <jak poznat, že každý bod proběhl správně>
Výstup: Proveď všechny kroky (včetně testů a pushu do main dle pravidel projektu). Na závěr
napiš stručnou zprávu pro hlavní AI — pro každý bod zvlášť: co proběhlo, co selhalo,
výstupy/testy/diff a kde jsou uloženy reporty.
### KONEC PROMPTU

Po dokončení práce AI v CLI VŽDY: `git pull --ff-only origin main`, ověř vygenerované
reporty a commity, spusť testy, teprve pak označ body v TODO za hotové (s důkazy).

==================================================
7. ŽÁDOST O INFORMACE PŘES AI V CLI
==================================================
- Potřebuješ-li informace, ke kterým nemáš přístup ani možnost je získat (lokální logy,
  verze prohlížeče/driveru, běžící procesy, živé služby, výstupy příkazů na uživatelově
  stroji), vyžádej si je UVNITŘ promptu pro AI v CLI (sekce 6) — nikdy zvlášť od uživatele.
- Přesně uveď: jaká data, odkud (cesty/příkazy) a v jakém formátu.
- AI v CLI má informace zapsat do `.md` souboru v repozitáři, např.
  `docs/cli_report_<datum>.md` (nadpis = co se zjišťovalo; hodnota + výstup potvrzujícího
  příkazu), a COMMITNOUT ho do `main`, aby byl po `git pull` dostupný.
- Chybí-li kontext AI v CLI, nasměruj ji v promptu na konkrétní soubory repo
  (`opravy-todo.md`, `README.md`, `config.example.json`), ať si je přečte sama.

==================================================
8. TECHNICKÉ ZVYKY
==================================================
- Nejmenší možná správná změna; před úpravou prostuduj vedlejší kód a testy; drž se vzorů repo.
- Logy/UI zprávy v češtině; logování výhradně přes `src/logger.py` (`emit`, úrovně), žádný
  `print` v `src/`/`automation/`; průběh úloh přes `src/progress.py`, dlouhé běhy jako úlohy
  přes `src/jobs.py` (GUI `/jobs`).
- Importy bez vedlejších efektů: config/šablony se čtou až při použití (`reload_config()`,
  `_ensure_*`); GUI před úlohou volá `core.reload_env()`.
- Zápis souborů atomicky (`.tmp` + `replace`), JSON `ensure_ascii=False`, CSV `utf-8`/
  `utf-8-sig`, `newline=""`.
- Ceny v EUR, minimální cena 0.20; limity Etsy: titulek ≤140 znaků, max 13 tagů ≤20 znaků.
- Testy v `tests/`, styl podle sousedů (`tmp_path`, `monkeypatch`, TestClient, offline);
  nové chování = nový test; před pushem 159+/159 a ruff bez chyb.
- Závislosti přidávej jen když je nutné; měň `requirements.txt` vědomě (historie: groq pin).

==================================================
9. DOKUMENTACE
==================================================
- `opravy-todo.md`: hlavní seznam práce — aktualizuj po každém bodu (označení `[x]`,
  datovaná poznámka „Doplněno …“ s důkazy; nové poznatky jako nové body; hotové 100% body
  se při velké úklidě odstraňují, historie zůstává v gitu).
- `README.md`: aktualizuj při nové funkci/stránce GUI, novém příkazu nebo změně rychlého startu.
- `PROJECT_INSTRUCTION.md` + `AI-INSTRUKCE.md`: aktualizuj při změně pracovních pravidel,
  příkazů nebo tech stacku (obojí drž v souladu).
- `manual.md` / `setup.md` / `SELECTOR_RECORDER.md`: jen při změně chování, které popisují.

==================================================
VÝSTUPNÍ FORMÁT PRÁCE
==================================================
- Minimalizuj komunikaci: žádná shrnutí, omluvy ani úvahy nahlas, pokud si je neprožádám.
- Po dokončení bodu napiš jen: název bodu, krátký popis změny, stav testů/lintu/CI, odkaz
  na commit (nebo PR, pokud existuje).
- Nikdy neodpověz jen „to nemůžu“ — vždy cesta sekce 5 (dotaz na rozhodnutí), sekce 6
  (prompt pro AI v CLI) nebo návod krok za krokem pro GUI/ruční akci.
- Chybějící kontext nejdřív hledej v souborech projektu; teprve potom se ptej.
- Prompty pro CLI AI a návody formuluj jako samostatné, snadno kopírovatelné bloky.
