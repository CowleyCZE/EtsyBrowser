# EtsyBrowser - Manuál

Návod k provozu EtsyBrowseru a řídicí vrstvy AI Etsy Manager. Hlavní cesta
na Etsy je oficiální API; Selenium uploader popsaný níže je jen omezený
fallback bez stealth chování.

## Obsah

1. [GUI a řídicí vrstva](#gui-a-řídicí-vrstva)
2. [Schvalovací brány a sazby](#schvalovací-brány-a-sazby)
3. [Selector Recorder](#selector-recorder)
4. [Uploader (fallback)](#uploader-fallback)
5. [CSV formát](#csv-formát)
6. [Pokročilé použití](#pokročilé-použití)
7. [Řešení problémů](#řešení-problémů)

---

## GUI a řídicí vrstva

Spusťte `bash start.sh` nebo `python -m gui` a otevřete
`http://127.0.0.1:8080`. GUI poslouchá jen na localhostu. Stránky řídicí
vrstvy:

- `/manager` – počty produktů, listingů, výzkumů a čekajících schválení;
  tabulka produktů s filtry kategorie/stav/období (`YYYY-MM`). Tlačítko
  „Importovat sklad a výzkumy“ založí/aktualizuje databázi ze skladu
  (Singles/Bundles, soubory produktů) a uložených výzkumů a hned vypíše
  report včetně nesrovnalostí; import je idempotentní a zdrojové soubory
  jen čte.
- `/manager/opportunities` – fronta příležitostí seřazená podle skóre;
  neznámé skóre je na konci a stav schválení výroby je viditelný.
- `/manager/approvals` – čekající schválení bran s tlačítky
  schválit/zamítnout; schválení platí 30 dní a je jednorázové.
- `/manager/analytics` – KPI, zdroje návštěvnosti, vyhledávací fráze,
  tabulka listingů a diagnostické hypotézy za období; chybějící data
  zůstávají neznámá, nevymýšlejí se. Etsy Stats nemá CSV export
  návštěvnosti, proto se snapshot (celek, zdroje, listingy, fráze)
  importuje CSV formulářem na téže stránce nebo přes MCP podle
  `docs/navstevnost-analytika.md`; objednávky se dál importují
  z CSV exportu Shop Manageru.
- `/manager/monitoring` – offline provozní kontroly: databáze
  (existence/integrita), úlohy, čekající schválení, stáří zálohy, volné
  místo na disku, přítomnost klíčů/tokenu (jen ano/ne, hodnoty se
  nezobrazují; vč. OPENROUTER_API_KEY, ETSY_SHARED_SECRET a
  ETSY_SHOP_ID), poslední ověřenou šifrovanou zálohu na Google
  Drive a test obnovy (záloha starší než 7 dní, selhaný pokus nebo
  test obnovy chybějící/starší než 90 dní = varování). Diagnostika přes
  MCP (`gui_diagnostics`) je výchozí offline; síťové kontroly klíčů
  jsou jen negenerující a zapínají se výslovným parametrem. Monitoring nikdy nespadne na chybě prostředí – problém
  ukáže jako kritickou/varovnou kontrolu. Poškozená databáze se na
  stránkách `/manager*` ukáže jako srozumitelná chybová stránka, ne
  chyba serveru; neplatné období jako upozornění nad formulářem.

Databáze je `data/manager.db` (přepis přes `MANAGER_DB_PATH`). Když ještě
neexistuje, založí ji první import tlačítkem na stránce `/manager`.
Zápisy provádějí funkce balíčku `manager/` volané z GUI akcí (import
skladu/výzkumů, CSV importy, schválení) nebo programově (skórování,
kalkulace, plánování, zálohy); vlastní CLI řídicí vrstva zatím nemá. Importy jsou idempotentní
a soubory skladu nemažou ani nepřesouvají. Zálohy a obnovu popisuje
[docs/zalohovani-databaze.md](./docs/zalohovani-databaze.md) a
[docs/provozni-runbook.md](./docs/provozni-runbook.md).

## Záloha textových úloh (OpenRouter)

Textové úlohy (SEO texty, průzkum trhu, prompty k obrázkům) jdou primárně
přes Groq. Když Groq selže (limit 429, výpadek, timeout, nedostupný model
nebo chybějící `GROQ_API_KEY`) a je nastavený `OPENROUTER_API_KEY`, pošle
se stejný prompt právě jednou na připnutý bezplatný model OpenRouteru
(výchozí `google/gemma-4-31b-it:free`; sekce `openrouter` v `config.json`,
nebo GUI → Nastavení). Kód odmítne model bez přípony `:free`, takže
placené volání nemůže vzniknout; náhodný router `openrouter/free` se
nepoužívá, protože práva k výstupu určují podmínky konkrétního modelu —
použitý poskytovatel a model se zapisují do logu pro licenční evidenci
(prompt ani klíč se nelogují). Požadavky jdou jen na poskytovatele, kteří
data nesbírají (`provider.data_collection=deny`); citlivá data přesto
neposílejte.

Limity free modelů: 20 požadavků/min a 50/den bez nákupu kreditů
(ověřeno 21. 12. 2026); neúspěšné pokusy se počítají, proto se záloha
neopakuje v cyklu. Zbývající denní limit ukazuje stránka Diagnostika.
Bez klíče nebo při vypnuté záloze (`openrouter.enabled=false`) se chování
nemění: úloha skončí původní chybou Groqu. Když selžou oba poskytovatelé,
úloha se zastaví s chybou uvádějící obě příčiny. Před publikací textů
podmínky použitého modelu znovu ověřte; publikace dál vyžaduje schválení
a licenční evidenci jako dosud.

## Přímé generování přes Cloudflare (body 124–128)

V kódu je registr povolených modelů a klient Cloudflare Workers AI pro
přesný model `@cf/black-forest-labs/flux-2-klein-4b` (FLUX.2 [klein] 4B,
Apache 2.0). Aliasy, FLUX.2 [dev], nekomerční klein 9B i neuvedené modely
se odmítnou před síťovým voláním. Klient posílá multipart prompt bez
tichých doplňků, vrací ověřený obrázek a metadata původu bez Account ID
a tokenu, opakuje jen bezpečné chyby a vyčerpanou denní kvótu neuronů
neopakuje. Lokální kompozice je hotová v bodu 127; maskované
nastavení, lokální diagnostika a denní kvótový ledger s interním
stropem 8 000 neuronů jsou hotové v bodu 128.
Token se vytváří v Cloudflare přes AI → Workers AI → Use REST API →
Create a Workers AI API Token a zadává se jen v lokálním GUI
**Nastavení → Klíče** do polí Cloudflare Account ID a Cloudflare
API token. Uloží se do lokálního `.env`, v GUI se nezobrazují a
nikdy nepatří do chatu ani GitHubu. Účet nech na Workers Free.
Detail: [docs/prime-generovani-cloudflare.md](./docs/prime-generovani-cloudflare.md)
a [docs/cloudflare-kvota-diagnostika.md](./docs/cloudflare-kvota-diagnostika.md).

Bod 125 přidává evidenci běhů/kandidátů v DB (migrace v11),
`03_Metadata/provenance.json` a automatické licenční záznamy kryjící
SHA-256 finálních souborů. Publikovatelný draft přímého generování
bez výběru majitele, pass kontrol značek/postav/textu/podobnosti,
úplné licence, provenance a AI disclosure v popisu neprojde ani přes
MCP, ani přes GUI/API cestu. Font, upscaler a mockup se dokládají
samostatně. Detail: [docs/evidence-generovani.md](./docs/evidence-generovani.md).

Bod 126 přidává dávky kandidátů (migrace v12), GUI
`/manager/candidates` s kontaktním listem, miniaturami, kontrolami
motivů a výběrem/zamítnutím majitele s důvodem a úpravami. Stejné
funkce umí MCP nástroje `manager_generation_batch_*`,
`manager_generation_candidate_*`,
`manager_generation_contact_sheet_create` a retenční nástroje.
Nevybrané soubory se po retenci (výchozí 14 dní) mažou jen po
náhledu a potvrzení majitele; vybrané, hashově změněné a soubory
mimo povolené kořeny se nemažou a metadata/SHA-256 zůstávají.

Bod 127 přidává lokální kompozici a tisk vybraného kandidáta v GUI
`/manager/candidates` i přes MCP: registr licencovaných fontů
(`data/font_registry.json`), text/okraje/pozadí/ořez/barvy, master
(výchozí nejdelší strana 5400 px), prodejní tiskové velikosti JPEG
sRGB 300 DPI, delivery ZIP, náhledy a vlastní syntetické mockupy,
šablony uložené v editoru mockupů vybrané jménem
(`stored_mockup_templates`, bod 143; rám z editoru, podmínkou je
licenční evidence v `data/mockup_template_licenses.json`) nebo
evidované externí šablony. Real-ESRGAN se použije jen
s existující binárkou/modely a očekávanými SHA-256 v `config.json`;
jinak kompozice použije poctivě označený Lanczos fallback. Font,
upscaler a mockup evidence kryje SHA-256 finálních, resp.
marketingových souborů a provenance se po výrobě exportuje znovu.
Detail: [docs/lokalni-kompozice-tisk.md](./docs/lokalni-kompozice-tisk.md).

Bod 128 přidává kartu kvóty a diagnostiky v GUI
`/manager/candidates`, odhad neuronů před generováním a MCP
nástroje diagnostiky, stavu ledgeru, odhadu a hlídaného živého
generování. Živý běh je dvoufázový, vyžaduje potvrzení majitele a
před sítí atomicky rezervuje celý odhad proti internímu stropu
8 000 neuronů za UTC den; nad strop se generování nespustí.
Diagnostika nevolá síť a tajemství ukazuje jen jako
nastaveno/nenastaveno.

## Schvalovací brány a sazby

AI doporučuje a připravuje; majitel schvaluje výrobu, publikaci, změnu ceny
a mazání. Bez schválení příslušná funkce balíčku `manager/` akci odmítne
a stav nemění. Publikace navíc vyžaduje úplnou licenční evidenci
produktu — evidence musí mít existující proof soubor, povolené
`allowed_use` pro komerční prodej a vazbu dokladu na assety
(`covered_assets`); publikaci blokují i nenahrané digitální soubory,
neplatná cena a nesplněný readiness checklist (bod 96). Zveřejnění
(aktivace draftu) z GUI navíc vynucuje publikační
bránu `manager.publication.assert_can_publish`: složka produktu se
namapuje na listing v databázi (přes `etsy.listing_id`
v `listing_data.json`, jinak přes složku/SKU) a bez úplné licenční
evidence a schválení publikace – včetně případu, kdy databáze nebo
záznam chybí – se aktivace odmítne; samotný checkbox nestačí. Mazání
produktu evidovaného v databázi vyžaduje schválení typu deletion
(neevidovaná složka bez záznamu v DB se maže jen po potvrzení
checkboxem). Přímé volání Etsy API (`automation/etsy_api.py`) brány ověřuje také:
aktivace evidovaného listingu projde publikační bránou, mazání draftu
vyžaduje schválení mazání, změna ceny schválení přesné ceny a tvorba
draftu evidovaného produktu schválení výroby/publikace; neevidovaná
položka projde s varováním do logu, nečitelná databáze akci zablokuje.
Schválení platí 30 dní a je jednorázové. Selenium fallback publikaci
neumí: `publish_listings: true` se odmítne před spuštěním prohlížeče
a ukládá se vždy jen koncept (bod 94); generované CSV má výchozí
`state=draft`. Brány Etsy API jsou fail-closed (bod 95): vytvoření
draftu vyžaduje SKU a whitelist polí (bez `state`), chybějící databáze
při existujícím skladu/registru akce blokuje, brána platí i pro upload
obrázků/souborů a o schváleních rozhoduje jen majitel v GUI.
Úlohy GUI a MCP sdílejí jednu frontu v SQLite (`data/jobs.db`, bod 101):
úloha z MCP je vidět a rušitelná v GUI a naopak, běh se serializuje
napříč procesy a historie se drží i v `data/jobs_history.json`. POST akce GUI
chrání CSRF token (double-submit cookie) vedle kontroly Host/Origin;
GET stránky migraci databáze nespouští, migrace běží při zápisových
akcích.

Neověřená vazba na Etsy (bod 86): `listing_id` jen z lokální evidence
(metadata/registr/databáze), které synchronizace na Etsy nepotvrdila,
se zobrazuje s varováním a blokuje nahrání dalšího draftu. Když majitel
na Etsy ověří, že listing neexistuje (např. pozůstatek smazaného
draftu), může v detailu produktu po potvrzení checkboxem chybnou vazbu
odstranit (bod 87): smaže se `listing_id`/`state`/`url` z metadat
(atomicky, předtím záloha `listing_data.json.bak-<čas>`), záznam
z `data/listing_registry.json` a vazba v databázi včetně záznamu do
`change_log`. Ověřenou vazbu (potvrzenou synchronizací/API) odstranit
nelze. Na Etsy se při tom nic nemaže ani nemění; produkt je pak znovu
„nový“ a lze ho nahrát jako draft.

Potvrzené sazby pro ČR/EUR (majitel, 12. 12. 2026; bez DIČ): listing
0,20 USD, transakční 6,5 %, platební zpracování 4 % + 0,30 EUR,
regulatorní 0 %, DPH na poplatcích Etsy 21 %. Do databáze je idempotentně
zapisuje `manager.pricing.seed_confirmed_fee_rates_cz`, MCP nástroj
`manager_fee_rates_seed_cz` (W, výchozí dry-run) nebo potvrzené tlačítko
v GUI `/manager/health`. Odlišná ručně upravená sazba je konflikt a seed
nic nepřepíše ani částečně nevloží. Listing poplatek v USD kalkulátor
přepočte jen kurzem dodaným volajícím; bez potvrzených sazeb pro danou
zemi/měnu odmítne počítat.

Body 131–134: kompozice po upscale prochází QC bránou (černý/bílý/
prázdný obraz, ztráta variance, dlaždicování, barevná odchylka); auto
režim při selhání Real-ESRGANu evidovaně fallbackuje na Lanczos a
explicitní Real-ESRGAN selhání odmítne. Denní API snapshoty aktivních
listingů (`views`/`num_favorers`, migrace v14) se sbírají read-only přes
MCP X dvoufázově nebo potvrzeným tlačítkem v `/manager/analytics` a
nejsou to Etsy Stats visits. `/manager/health` a MCP
`manager_listing_health` read-only ukazují stav listingů a
prioritizovaný další krok. Detail:
[docs/qc-poplatky-snapshoty-health.md](./docs/qc-poplatky-snapshoty-health.md).

---

## Autonomie a provoz (body 135–142)

Stránka **Autonomie** (`/manager/autonomy`) je jediné místo, kde majitel
aktivuje autonomní politiku, zvyšuje limity a uvolňuje kill switch.
MCP může politiku jen navrhnout jako draft a kill switch zapnout.
Výchozí politika i všechny scheduler úlohy jsou vypnuté; bez aktivní
politiky se externí pipeline/delivery/experiment/listing akce zastaví
na `needs_owner`.

Na stránce jsou přehledy pipeline běhů, Drive delivery evidencí,
scheduleru/watchdogu, objednávek/recenzí/problémů, vizuálního QC,
experimentů a FX. Scheduler timer se instaluje přes
`bash deploy/scheduler-setup.sh` a výchozí se nezapíná; zapnutí je
vědomý krok majitele. Podrobný popis, bezpečnostní hranice a MCP
nástroje jsou v `docs/autonomie-a-provoz.md`.

## Selector Recorder

Nástroj pro automatické zaznamenávání CSS selektorů z Etsy formulářů. Umožňuje dynamickou konfiguraci bez nutnosti ruční úpravy kódu.

### Proč používat Selector Recorder?

Etsy pravidelně mění své webové rozhraní. Selektory v kódu mohou přestat fungovat. Selector Recorder vám umožní:

- Automaticky najít elementy na stránce
- Interaktivně kliknout na elementy a zaznamenat jejich selektory
- Uložit konfiguraci pro budoucí použití

### Režimy

#### Automatický režim

Automaticky prohledá stránku a pokusí se najít běžné elementy Etsy.

```bash
python src/selector_recorder.py \
  --url "https://www.etsy.com/your/shops/NAZEV/listings/new" \
  --mode auto
```

**Co hledá:**

| Typ elementu | Popis |
|--------------|-------|
| `login_email` | Pole pro email |
| `login_password` | Pole pro heslo |
| `title_input` | Název produktu |
| `description_editor` | Editor popisu |
| `price_input` | Cena |
| `quantity_input` | Množství |
| `image_upload` | Upload obrázků |
| `tags_input` | Štítky |
| `digital_checkbox` | Digitální produkt |
| `publish_button` | Tlačítko publikovat |

#### Interaktivní režim

Manuální zaznamenávání selektorů klikáním na elementy.

```bash
python src/selector_recorder.py \
  --url "https://www.etsy.com/your/shops/NAZEV/listings/new" \
  --mode interactive
```

**Postup:**

1. Spustí se prohlížeč s Etsy
2. Přihlaste se manuálně (pokud je třeba)
3. Klikněte na element, který chcete zaznamenat
4. V konzoli zadejte typ elementu
5. Opakujte pro další elementy
6. Stiskněte `s` pro uložení

**Klávesové zkratky:**

| Klávesa | Akce |
|---------|------|
| `1` | title_input |
| `2` | description_editor |
| `3` | price_input |
| `4` | quantity_input |
| `5` | image_upload |
| `6` | tags_input |
| `7` | digital_checkbox |
| `8` | category_button |
| `9` | publish_button |
| `0` | save_draft_button |
| `l` | Zobrazit dostupné typy |
| `d` | Smazat poslední |
| `s` | Uložit a ukončit |
| `q` | Ukončit bez uložení |
| `h` | Nápověda |

#### Kombinovaný režim

Spustí automatický režim, pak umožní ruční doladění.

```bash
python src/selector_recorder.py \
  --url "https://www.etsy.com/your/shops/NAZEV/listings/new" \
  --mode both
```

### Pokročilé možnosti

```bash
# S existujícím profilem prohlížeče
python src/selector_recorder.py \
  --url "URL" \
  --user-data-dir "C:/Users/Uzivatel/AppData/Local/Google/Chrome/User Data"

# Výstup do jiného souboru
python src/selector_recorder.py \
  --url "URL" \
  --output "custom_selectors.json"

# Headless režim
python src/selector_recorder.py \
  --url "URL" \
  --headless
```

---

## Uploader (fallback)

Skript pro výjimečné nahrávání přes prohlížeč, když API cesta selže nebo
není dostupná. Nejdřív použijte dry-run (validace CSV bez prohlížeče):
`python -m src.uploader --mode bulk --dry-run`. Skutečné spuštění se
zapisuje s důvodem do `logs/selenium_fallback_usage.jsonl`.

### Základní použití

#### Hromadný režim (všechny produkty z CSV)

```bash
python -m src.uploader --mode bulk
```

#### Jeden produkt

```bash
python -m src.uploader --mode single --product-id 1
```

#### S vlastním CSV

```bash
python -m src.uploader --mode bulk --csv moje_produkty.csv
```

#### S vlastními selektory

```bash
python -m src.uploader \
  --mode bulk \
  --selectors "src/selectors.json"
```

### Parametry příkazové řádky

| Parametr | Popis | Výchozí |
|----------|-------|---------|
| `--mode` | Režim: `single` nebo `bulk` | `bulk` |
| `--csv` | Cesta k CSV souboru | `products.csv` |
| `--config` | Konfigurační soubor | `config.json` |
| `--selectors` | Selektory soubor | `src/selectors.json` |
| `--product-id` | ID produktu (pro single mode) | - |
| `--headless` | Spustit bez GUI | Ne |

### Průběh nahrávání

1. **Přihlášení** - Otevře Etsy a přihlásí se
2. **Načtení CSV** - Načte produkty ze souboru
3. **Cyklus produktů:**
   - Navigace na stránku nového inzerátu
   - Vyplnění údajů (název, popis, cena, množství)
   - Nahrání obrázků
   - Nastavení štítků
   - Uložení/publikování podle zvoleného toku a schvalovacích bran
   - Pevná zdvořilostní pauza mezi kroky (bez napodobování člověka)
4. **Výsledky** - Souhrn úspěšných/neúspěšných

### Výstup

```
==================================================
UPLOAD RESULTS
==================================================
Total products: 10
Successful: 8
Failed: 2
Time elapsed: 1542.3s
==================================================
```

---

## CSV formát

### Struktura souboru

```csv
title,description,price,tags,category_path,image_paths,shop_section_id
```

### Popis sloupců

| Sloupec | Povinný | Popis | Příklad |
|---------|---------|-------|---------|
| `title` | Ano | Název produktu (max 140 znaků) | "Neon City Print" |
| `description` | Ano | Popis (HTML povoleno, max 5000 znaků) | "<b>Digital print</b>..." |
| `price` | Ano | Cena v USD | 12.99 |
| `tags` | Ano | 13 štítků oddělených čárkami | "digital,art,neon,modern" |
| `category_path` | Doporučeno | Cesta ke kategorii | "Art&Collectibles:Prints:DigitalPrints" |
| `image_paths` | Doporučeno | Cesty k obrázkům (max 10, oddělené `;`) | "./images/img1.jpg;./images/img2.jpg" |
| `shop_section_id` | Volitelně | Sekce obchodu | "Digital Prints" |

### Příklad

```csv
title,description,price,tags,category_path,image_paths,shop_section_id
"Neon Cityscape","<b>AI-generated neon cityscape digital print</b>. Perfect for modern wall decor. High resolution 300 DPI. Instant download.",14.99,"digital art,neon,cityscape,modern,wall art,printable,AI art,abstract,night city","Art&Collectibles:Prints:DigitalPrints","./images/neon01.jpg;./images/neon02.jpg","AI Digital Prints"
"Abstract Waves","<b>Beautiful abstract waves</b> with calming blue tones. Perfect for bedroom or office. Digital download ready.",12.99,"digital art,abstract,waves,ocean,blue,modern art,printable","Art&Collectibles:Prints:DigitalPrints","./images/waves01.jpg","AI Digital Prints"
```

### Tipy pro CSV

1. **Uvozovky** - Používejte pro texty s čárkami
2. **HTML v popisu** - Podporováno: `<b>`, `<i>`, `<br>`, `<ul>`, `<li>`
3. **Obrázky** - Maximálně 10 na produkt
4. **Štítky** - Maximálně 13, každý max 20 znaků

---

## Pokročilé použití

### Profil Chrome

Uploader parametr `--user-data-dir` nemá; existující profil Chrome umí
použít jen Selector Recorder (`python src/selector_recorder.py --url URL
--user-data-dir CESTA`). Pro běžnou práci používejte Etsy API/OAuth.

### Pauzy a limity

`delay_min`/`delay_max` a `max_products_per_hour` v `config.json` řídí
zdvořilostní tempo fallbacku. Neslouží k obcházení ochran Etsy; při
narazení na ochranu fallback zastavte a použijte API nebo ruční postup.

### Logy

Logy se ukládají do složky `logs/`:

```
logs/
├── etsy_uploader_20240215_143022.log
├── error_login_failed_20240215_143045.png
└── error_upload_error_20240215_144512.png
```

---

## Řešení problémů

### Selektory nefungují

1. Spusťte Selector Recorder znovu
2. Zkontrolujte `src/selectors.json`
3. Použijte interaktivní režim

### Ochrana Etsy / captcha

- Nepřidávejte stealth, přepis user agenta ani napodobování člověka.
- Fallback zastavte; použijte oficiální API nebo úkon proveďte ručně.
- Captchu řešte jen ručně ve vlastním prohlížeči, automatizovaně ji neobcházejte.

### Přihlášení selže

- Zkontrolujte přihlašovací údaje v lokální konfiguraci (mimo git)
- 2FA nevypínejte; přihlaste se ručně, nebo použijte API/OAuth cestu

### Captcha

- Řešte manuálně v otevřeném prohlížeči
- Po vyřešení pokračuje skript automaticky

### Chybějící obrázky

- Zkontrolujte cesty v CSV
- Používejte relativní cesty od umístění skriptu

### Chyby s CSV

- Ověřte formát v Excelu/LibreOffice
- Používejte UTF-8 kódování
- Zkontrolujte záhlaví sloupců

---

## Aktualizace při změně Etsy UI

Když Etsy aktualizuje rozhraní:

```bash
# 1. Zálohovat selektory
cp src/selectors.json src/selectors.json.backup

# 2. Spustit recorder
python src/selector_recorder.py \
  --url "https://www.etsy.com/your/shops/NAZEV/listings/new" \
  --mode both

# 3. Otestovat
python -m src.uploader --mode single --product-id 1
```

---

## Bezpečnostní upozornění

⚠️ **Důležité:**

1. Hlavní cesta je oficiální Etsy API; Selenium je jen měřený fallback.
2. Fallback nesmí používat stealth ani obcházet ochrany Etsy.
3. Publikace vyžaduje licenční evidenci a schválení majitele; GUI aktivace i přímá API aktivace evidovaného listingu to vynucují publikační bránou, Selenium cesta mimo GUI bránu technicky neověřuje (viz Schvalovací brány a sazby).
4. Tajemství patří jen do lokálních `.env` souborů, nikdy do gitu ani databáze.
5. Manuální body a rizika eviduje `vyvoj.md` (klíče, živá ověření, selektory).
