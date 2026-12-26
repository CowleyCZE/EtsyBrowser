# EtsyBrowser - Kompletní automatizační systém pro Etsy

Lokální systém pro digitální obchod StorkVisionArt: výkonné jádro EtsyBrowser
(generování a úprava wall-art, mockupy, sklad, Etsy API) a nad ním řídicí
vrstva AI Etsy Manager (`manager/`, lokální SQLite) pro evidenci příležitostí,
schvalování, ceny, analytiku a plánování. Hlavní cesta na Etsy je oficiální
API; Selenium zůstává jen omezený, měřený fallback bez stealth chování.

## 📌 Části systému

### 1. **EtsyBrowser (výkonné jádro)**
Průzkum trhu, AI generování, tiskové soubory, mockupy, sklad produktů,
synchronizace a drafty přes oficiální Etsy API. Živé akce na Etsy se
neprovádějí bez potvrzení majitele.

### 2. **AI Etsy Manager (řídicí vrstva)**
Balíček `manager/` nad SQLite databází `data/manager.db` (cestu lze přepsat
`MANAGER_DB_PATH`). Eviduje produkty, příležitosti a skóre, schválení a audit,
náklady a ceny, objednávky/návštěvnost z exportů, experimenty, sezónní a
marketingový plán, checklisty nových typů produktů, lokalizace a verze
listingů. Návrh: [docs/navrh-ridici-vrstvy.md](./docs/navrh-ridici-vrstvy.md),
datový slovník: [docs/datovy-slovnik.md](./docs/datovy-slovnik.md).

### 3. **Selenium Uploader (jen fallback)**
Používá se jen tehdy, když API cesta pro konkrétní úkon selže nebo není
dostupná. Bez stealth knihovny, přepisu user agenta, skrývání automatizace
i napodobování člověka; každé skutečné použití se zapisuje do
`logs/selenium_fallback_usage.jsonl`. Audit a přijaté riziko:
[docs/audit-api-vs-selenium.md](./docs/audit-api-vs-selenium.md).

---

## 🚀 Rychlý start

### GUI (doporučeno – vše ovládat z prohlížeče)

```bash
bash start.sh
```

Skript sám vytvoří virtuální prostředí (`.venv`), nainstaluje závislosti a spustí GUI.
Alternativně ručně:

```bash
pip install -r requirements.txt
python -m gui
```

Pak otevři v prohlížeči **http://127.0.0.1:8080** (GUI běží jen lokálně; port jde změnit přes `GUI_PORT`, při obsazení zvolí skript další volný). Klíče a hesla se do prohlížeče neposílají – nastavíš je na stránce **Nastavení** (uloží se do `.env` / `config.json`).

Přehled stránek: Přehled (`/`), Generovat (`/generate`), Sklad produktů
(`/products`), Řídicí vrstva (`/manager`), Příležitosti
(`/manager/opportunities`), Schválení (`/manager/approvals`), Analytika
(`/manager/analytics`, včetně importu CSV exportů), Monitoring
(`/manager/monitoring`), Autonomie (`/manager/autonomy`), Co doplnit
(`/health`), Diagnostika (`/diagnostics`), Mockupy (`/mockups`), Selenium
upload (`/uploader`), Migrace (`/migrate`), Úlohy (`/jobs`), Etsy připojení
(`/etsy`) a Nastavení (`/settings`). Schválení bran a import CSV jdou
přímo z GUI; ostatní zápisy do databáze provádějí funkce balíčku
`manager/`. Pokud databáze ještě neexistuje, stránky to vysvětlí místo
chyby; GET přehledy migraci nespouští, migrace běží při zápisových
akcích (před migrací
vznikne záloha).

Stránka **Mockupy** umožňuje vyzkoušet šablonu s vlastním obrázkem (nahrání souboru, obrázek z fronty `_To_Edit` nebo zdrojový obrázek produktu ze skladu), náhled vykreslí stejná funkce jako při generování produktů a výsledný mockup lze stáhnout nebo uložit přímo do `02_Marketing_Assets` vybraného produktu. Šablony uložené v editoru mockupů lze při vytváření produktů vybrat jménem (`stored_mockup_templates`, bod 143); rám se bere z editoru a podmínkou je licenční evidence šablony uložená v editoru (`data/mockup_template_licenses.json`), bez ní se šablona fail-closed odmítne.

### Instalace závislostí (pro CLI)

```bash
pip install -r requirements.txt
```

### MCP/OpenAPI server pro AI klienty

Vedle GUI (port 8080) běží servisní server pro AI klienty (ChatGPT, Le Chat…)
na portu **8765**: MCP Streamable HTTP na `/mcp`, REST na `/api/v1/<nástroj>`
s popisem v `/openapi.json` a stav na `/health`. `bash start.sh` ho spouští
automaticky; ručně: `python -m mcp_server.server` (HTTP) nebo
`python -m mcp_server` (stdio pro lokální CLI klienty). Přístup chrání
scopes R/W/X/D podle klíčů `MCP_READ_KEY`/`MCP_WRITE_KEY`/`MCP_ADMIN_KEY`
(viz `.env.example`, bez klíče server vrací 503); publikace a další
obchodní akce zůstávají za schvalovacími branami majitele, které nejdou
vypnout env proměnnou. Vystavení pro Muse jen cestou `/mcp` přes
Tailscale Serve: `bash deploy/muse-setup.sh` a
[docs/muse-ovladani-navod.md](./docs/muse-ovladani-navod.md); napojení
dalších klientů: [docs/mcp-a-ai-konektory.md](./docs/mcp-a-ai-konektory.md).
249 nástrojů (R118/W93/X31/D7; write scope 242) pokrývá výrobu, produkty/mockupy,
manager zápisy, živý Etsy, přenos souborů (chunk upload/download
s hashem a karanténou), šifrovanou zálohu na Google Drive
i vzdálenou aktualizaci a body 135–142: autonomní politiku s kill
switchem, pipeline, Drive delivery, scheduler/watchdog, objednávky/
recenze, vizuální QC, experimenty a listing operace/FX. Autonomie je
výchozí vypnutá a aktivuje ji jen majitel v GUI `/manager/autonomy`;
souhrn je v [docs/autonomie-a-provoz.md](./docs/autonomie-a-provoz.md).
Tabulka pokrytí
GUI rout a výjimek
majitele je v [docs/mcp-pokryti-gui.md](./docs/mcp-pokryti-gui.md),
katalog v `docs/mcp-tool-catalog.json`.

### Řídicí vrstva a testy

Řídicí vrstva nemá vlastní CLI; používá se z GUI přehledů a funkcí balíčku
`manager/` (importy, skórování, brány, kalkulace, zálohy). Ověření celého
projektu běží offline:

```bash
python -m pytest tests
ruff check . --select E9,F63,F7,F82
```

Testy nesmí volat živé Etsy/Groq/Pollinations/Cloudflare API; `tests/conftest.py`
blokuje síť. Strategie a baseline: [docs/testovaci-strategie.md](./docs/testovaci-strategie.md).

### Auto Etsy (AI Systém)

#### Konfigurace
Přejmenujte soubor `.env.example` na `.env` a doplňte své údaje:
- **GROQ_API_KEY**: generování promptů a SEO textů
- **OPENROUTER_API_KEY** (volitelný): záloha textových úloh při výpadku či
  limitu Groqu; volá se jen připnutý bezplatný model s příponou `:free`
  (výchozí `google/gemma-4-31b-it:free`, ověřeno 21. 12. 2026: kontext
  262 144 tokenů, váhy Apache 2.0; alternativa `z-ai/glm-5.3:free` má
  vlastní GLM-5.3 licenci). Limity free modelů jsou 20 požadavků/min a
  50/den bez nákupu kreditů — kredity se nekupují (rozpočet 0 €) a kód
  placený model odmítne. Bez klíče záloha neběží a vše funguje jako dosud.
  Nastavení: GUI → Nastavení (klíč i sekce OpenRouter), sekce `openrouter`
  v `config.json` (vzor `config.example.json`); zbývající denní limit
  ukazuje stránka Diagnostika. Požadavky jdou jen na poskytovatele, kteří
  data nesbírají (`provider.data_collection=deny`); přesto neposílejte
  citlivá data, jen témata, klíčová slova a SEO zadání. Podmínky modelu
  před publikací textů znovu ověřte (práva k výstupu určují podmínky
  konkrétního modelu, použitý model se zapisuje do logu).
- **POLLINATIONS_API_KEY**: generování obrázků (sk_ klíč z enter.pollinations.ai; vyžaduje kladný Quest/placený zůstatek Pollen)
- volitelně **POLLINATIONS_MODEL**: kanonické ID modelu (prázdné = `black-forest-labs/flux.1-schnell`, Apache 2.0; alias `flux` se kvůli licenční evidenci nepoužívá) a **POLLINATIONS_SEED**
- **CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN**: základ přímého
  generování přes Cloudflare Workers AI (bod 124). Registr povoluje jen
  přesný model `@cf/black-forest-labs/flux-2-klein-4b` pod Apache 2.0;
  aliasy a nekomerční varianty klient odmítne před síťovým voláním.
  Evidence generování, provenance.json a licenční brána kryjící
  hashe finálních souborů jsou hotové v bodu 125; dávky kandidátů,
  kontaktní list, GUI/MCP výběr majitele a retenční úklid
  nevybraných souborů v bodu 126. Lokální kompozice je hotová
  v bodu 127 a maskované nastavení, diagnostika i denní kvótový
  ledger s interním stropem 8 000 neuronů v bodu 128. Postup a
  limity popisují
  [docs/prime-generovani-cloudflare.md](./docs/prime-generovani-cloudflare.md),
  [docs/evidence-generovani.md](./docs/evidence-generovani.md) a
  [docs/cloudflare-kvota-diagnostika.md](./docs/cloudflare-kvota-diagnostika.md).
  Účet nech na Workers Free, token patří jen do lokálního `.env`.
  Body 131–134 přidávají QC bránu upscaleru s evidovaným Lanczos
  fallbackem, bezpečný seed potvrzených CZ/EUR poplatků, denní API
  snapshoty views/favorites oddělené od Stats visits a read-only
  listing health v GUI `/manager/health`; detail je v
  [docs/qc-poplatky-snapshoty-health.md](./docs/qc-poplatky-snapshoty-health.md).

Na stránce Generovat lze vygenerovat 2–4 varianty návrhu (různé seedy) do
fronty nebo pozadí mockupů do `automation/1_Mockup_Sablony/pozadi_ai`; ke
každému obrázku vznikne doklad původu `.pollinations.json`. Při nedostatku
Pollen (HTTP 402) generování zastaví a aplikace nikdy sama nedobíjí.
- **ETSY_API_KEY / ETSY_SHOP_ID**: údaje z Etsy Developer Console
- **ETSY_ACCESS_TOKEN**: OAuth2 token pro Etsy API
- volitelně **ETSY_TAXONOMY_ID** a přihlašovací údaje pro Selenium fallback

Tajemství patří jen do lokálního `.env` / `oauth/.env`, nikdy do gitu ani
do databáze řídicí vrstvy.

#### Spuštění

```bash
python automation/super_robot.py
```

#### Ovládání systému (Menu)

1. **Spustit Generátor (Full Flow)**
   - Robot provede průzkum trhu
   - Vygeneruje 5 tematických obrazů (Bundle)
   - Vytvoří tiskové soubory v různých poměrech stran
   - Vygeneruje 8 profesionálních mockupů
   - Připraví SEO metadata a nabídne nahrání na Etsy

2. **Spustit SOLO úpravy**
   - Zpracuje všechny obrázky v `automation/00_Input_Queue/_To_Edit`
   - Pro každý obrázek vytvoří samostatný produkt (Single), mockupy a metadata

3. **Generovat ze seznamu**
   - Načte prompty ze souboru `data/prompts.json` a hromadně vygeneruje umění

4. **Browser Mode (Mockupy)**
   - Interaktivní režim pro procházení složek a ruční generování mockupů

5. **Testování mockupu**
   - Umožňuje vyzkoušet konkrétní šablonu na jednom obrázku

6. **Kalibrační Server**
   - Spustí lokální webový server pro přesné nastavení pozic obrazů v mockup šablonách

7. **Archivovat staré soubory**
   - Přesune zpracované vstupy do složky `automation/03_Archive` podle měsíce

### Selenium Uploader (fallback)

Nejdřív vždy ověřte cestu přes Etsy API. Fallback spouštějte jen s důvodem,
který se zapíše do logu využití, a nikdy jím neobcházejte schvalovací brány.
Dry-run validuje CSV bez prohlížeče a bez nahrávání:

```bash
python -m src.uploader --mode bulk --dry-run
```

#### Konfigurace

`config.json` je lokální soubor mimo git (vzor `config.example.json`).
Vyplňte jen údaje potřebné pro fallback:

```json
{
  "etsy_url": "https://www.etsy.com/your/shops/NAZEV_OBCHODU/manage",
  "email": "vas_email@email.com",
  "password": "vase_heslo"
}
```

#### Konfigurace selektorů

```bash
python src/selector_recorder.py \
  --url "https://www.etsy.com/your/shops/NAZEV/listings/new" \
  --mode both
```

#### Spuštění

```bash
# Hromadné nahrávání
python -m src.uploader --mode bulk

# Jeden produkt (testování)
python -m src.uploader --mode single --product-id 1
```

---

## 📁 Struktura projektu

### Auto Etsy

- `automation/00_Input_Queue/`: Místo pro vaše vstupy (obrázky k úpravě, seznamy promptů)
- `automation/01_System_Core/`: Jádro systému (skripty, šablony mockupů, konfigurace)
- `automation/02_Warehouse/`: Hotové produkty připravené k prodeji
  - `Singles/`: Jednotlivé obrazy
  - `Bundles/`: Sady obrazů
- `automation/03_Archive/`: Historie zpracovaných souborů
- `automation/04_Delivery/`: Doručovací soubory (ZIPy)
- `data/prompts.json`: Konfigurační soubor pro generování
- `data/archive/`: Archiv starších verzí konfiguračních souborů

### Selenium Uploader

- `src/uploader.py`: Hlavní skript pro nahrávání
- `src/selector_recorder.py`: Nástroj pro zaznamenávání selektorů
- `src/browser_utils.py`: Pomocné funkce pro Selenium
- `src/fill_csv.py`: Zpracování CSV
- `src/logger.py`: Logování
- `src/selectors.json`: Konfigurace selektorů
- `images/`: Obrázky produktů
- `products.csv`: Data produktů

---

## 🎯 Funkce

### Auto Etsy

- **AI Generování**: Pollinations (kanonicky FLUX.1 schnell) pro stávající obrázkový tok, registr a klient Cloudflare Workers AI pro přímé generování FLUX.2 [klein] 4B (bod 124), evidence generování/provenance.json/licenční brána hashů (bod 125; kandidáti/GUI v bodech 126–128), Groq (záloha OpenRouter `:free`) pro texty; Gemini se nepoužívá (jen ruční debug skript)
- **Průzkum trhu**: Analyzuje trendy a konkurenční produkty
- **Mockup generátor**: Vytváří profesionální mockupy pro prezentaci
- **SEO optimalizace**: Generuje titulek, popis a tagy
- **Automatické nahrávání**: Nahrává drafty na Etsy prostřednictvím API
- **Hromadné akce ve skladu**: Zaškrtnutí více produktů → hromadná příprava ZIPů nebo nahrání draftů jako jedna úloha
- **Watchdog fronty (opt-in)**: Automatické zpracování nových obrázků ve frontě `_To_Edit` (přepínač v Nastavení)
- **Synchronizace s Etsy**: Stavy, titulky a ceny listingů se z Etsy zpětně aktualizují do lokálních produktů (stránka Etsy, tabulka rozdílů)
- **Diagnostika**: Stránka `/diagnostics` — kontrola klíčů, Etsy tokenu, upscaleru a volného místa na disku před generováním
- **Řídicí vrstva (AI Etsy Manager)**: Lokální SQLite databáze (`manager/`) nad skladem produktů — import produktů/výzkumů, přehled na stránce `/manager`, fronta produktových příležitostí se skórováním 100 bodů na stránce `/manager/opportunities`, schvalovací brány a audit, kalkulace poplatků a čistého příspěvku ze sazeb `fee_rates` potvrzených majitelem pro ČR/EUR 12. 12. 2026 (`seed_confirmed_fee_rates_cz`; listing 0,20 USD se přepočte jen dodaným kurzem), evidence nákladů, simulace ceny/slevy, oddělená tržní vs. interní doporučená cena, import objednávek z exportu Shop Manageru a snapshotů návštěvnosti z Etsy Stats (celek, zdroje, listingy a fráze bez dvojího započtení), KPI dashboard na stránce `/manager/analytics`, provozní monitoring na stránce `/manager/monitoring` (offline kontroly databáze, záloh, disku a přítomnosti klíčů), týdenní report a diagnostické hypotézy, evidence experimentů (bez výchozího stavu nelze uzavřít), sezónní kalendář podle země se zpětnými termíny výroby/publikace, marketingový plánovač obsahu navázaný na listingy a vyhodnocení kanálů z naměřených výsledků (chybějící data zůstávají neznámá), výrobní checklisty nových typů produktů (PDF plánovače, Canva šablony s kontrolou přístupového odkazu, grafické prvky s povinnou licenční evidencí), evidence lokalizací s lidskou kontrolou a historie verzí listingů s návratem; návrh v `docs/navrh-ridici-vrstvy.md`, plán vývoje ve `vyvoj.md`
- **Náhledy ořezů**: Fronta na stránce Generovat ukáže miniaturu středového ořezu pro každou tiskovou velikost; v Nastavení lze vybrat vyráběné velikosti (varování při ořezu >30 % obrazu)

### Selenium Uploader

- **Selector Recorder**: Automatická detekce a konfigurace CSS selektorů
- **Režim jednoho produktu**: Nahrání jednoho produktu pro testování
- **Hromadný režim**: Nahrání všech produktů z CSV souboru
- **Bez stealth chování**: žádná stealth knihovna, přepis user agenta,
  skrývání automatizace ani napodobování lidských pauz/pohybů; jen pevné
  zdvořilostní pauzy a obyčejné posunutí stránky
- **Měření využití**: skutečné spuštění se zapisuje s důvodem do
  `logs/selenium_fallback_usage.jsonl`
- **Selektory**: zaznamenané selektory ze `src/selectors.json` (Selector
  Recorder) upload používá přednostně, vestavěné zůstávají jako záloha
  (bod 105); ukládá se vždy jen koncept (bod 94)

---

## 📄 Dokumentace

| Soubor | Popis |
|--------|-------|
| [setup.md](./setup.md) | Instalace a konfigurace |
| [manual.md](./manual.md) | Provoz GUI, řídicí vrstvy a fallbacku |
| [SELECTOR_RECORDER.md](./SELECTOR_RECORDER.md) | Dokumentace Selector Recorderu |
| [docs/navrh-ridici-vrstvy.md](./docs/navrh-ridici-vrstvy.md) | Návrh řídicí vrstvy, brány, bezpečnost |
| [docs/datovy-slovnik.md](./docs/datovy-slovnik.md) | Tabulky, pole, zdroje a typy informací |
| [docs/provozni-runbook.md](./docs/provozni-runbook.md) | Zálohy, obnova, rotace klíčů, chyby |
| [docs/zalohovani-databaze.md](./docs/zalohovani-databaze.md) | Zálohování a obnova SQLite databáze |
| [docs/audit-api-vs-selenium.md](./docs/audit-api-vs-selenium.md) | API vs. Selenium fallback |
| [docs/testovaci-strategie.md](./docs/testovaci-strategie.md) | Offline testy a baseline |
| [docs/changelog-systemu.md](./docs/changelog-systemu.md) | Verzování dokumentu systému |
| [docs/autonomie-a-provoz.md](./docs/autonomie-a-provoz.md) | Autonomní politika, pipeline, delivery, scheduler, objednávky, QC, experimenty a limity majitele (body 135–142) |
| [docs/gemini-deep-research.md](./docs/gemini-deep-research.md) | Gemini Deep Research jako ruční bezplatný zdroj rešerší: generátor zadání a import zprávy v GUI `/manager/research` (bod 144) |
| [docs/audit-funkci-2026-12-22.md](./docs/audit-funkci-2026-12-22.md) | Audit funkcí GUI vs. MCP (body 91–119) |
| [docs/cloudove-zalohy.md](./docs/cloudove-zalohy.md) | Šifrovaná záloha na Google Drive přes rclone, retence a test obnovy |
| [docs/navstevnost-analytika.md](./docs/navstevnost-analytika.md) | Snapshot návštěvnosti z Etsy Stats, dimenze, dashboard a týdenní rytmus |
| [docs/nasazeni-a-monitoring.md](./docs/nasazeni-a-monitoring.md) | Nasazení a provozní monitoring |
| [docs/limity-ai-tarifu-2026-12-17.md](./docs/limity-ai-tarifu-2026-12-17.md) | Limity AI tarifů a rozpočet 0 € |
| [docs/pravidla-etsy-ai-disclosure-2026-12-17.md](./docs/pravidla-etsy-ai-disclosure-2026-12-17.md) | Etsy AI disclosure pravidla |
| [docs/inventura-skladu-2026-12-17.md](./docs/inventura-skladu-2026-12-17.md) | Inventura skladu k 17. 12. 2026 |
| [docs/licencni-audit-2026-12-14.md](./docs/licencni-audit-2026-12-14.md) | Licenční audit produktů a šablon |
| [docs/aktualizace-zavislosti.md](./docs/aktualizace-zavislosti.md) | Postup aktualizace závislostí |
| [vyvoj.md](./vyvoj.md) | Vývojový plán a stav bodů |

---

## 🔧 Technický stack

- **Python 3.11+** (3.10 je EOL od října 2026 a opravený Pillow 13 pro něj neexistuje; notebook majitele má 3.12)
- **FastAPI + Uvicorn + Jinja2** – lokální GUI (`python -m gui`, port 8080)
- **SQLite** (standardní knihovna) – databáze řídicí vrstvy, verzované migrace
- **Selenium 4.15.2 + WebDriver Manager 4.0.1** – jen fallback
- **Pillow 13.x, NumPy 1.26.2** – obrázky a perspektiva mockupů
- **Requests, Groq SDK, python-dotenv** – API a konfigurace
- **pytest + httpx, ruff** – offline testy a lint

---

## 📊 Podporovaná pole Etsy

### Povinná
- Název produktu
- Popis (HTML)
- Cena
- Množství (999 pro digitální)
- Obrázky (až 10)

### Volitelná
- Štítky (max 13)
- Kategorie
- Sekce obchodu
- Digitální produkt (automaticky nastaveno)

---

## 📝 CSV formát

```csv
title,description,price,tags,category_path,image_paths,shop_section_id
"Název","<b>Popis</b>",12.99,"tag1,tag2,tag3","Art&Collectibles:Prints:DigitalPrints","./images/img1.jpg","Sekce"
```

---

## 🔍 Integrace s Etsy

### Auto Etsy (API)
Systém po dokončení každého produktu položí dotaz:
`❓ Chceš tento produkt nahrát na Etsy jako draft? (y/n)`

Při volbě **y** dojde k:
1. Vytvoření nového listingu jako **Draft**
2. Automatickému nahrání všech 8 vygenerovaných mockupů
3. Nastavení názvu, tagů a ceny dle vygenerovaných metadat

### Selenium Uploader
Nahrává produkty prostřednictvím prohlížeče Chrome s automatizovanými akcemi.

---

## ⚠️ Řešení problémů

### Selektory nefungují
Spusťte Selector Recorder znovu:
```bash
python src/selector_recorder.py --url "URL" --mode both
```

### Fallback narazí na ochranu Etsy
- Nepřidávejte stealth ani napodobování člověka a ochranu neobcházejte.
- Zastavte fallback, použijte oficiální API, nebo úkon proveďte ručně.
- Důvod a výsledek zapište; využití fallbacku se měří pro rozhodnutí o jeho vyřazení.

### Captcha
- Řešte manuálně v prohlížeči
- Skript pokračuje automaticky po vyřešení

---

## 🛡️ Bezpečnostní upozornění

Hlavní cesta je oficiální Etsy API. Selenium fallback je zdokumentovaná
výjimka s přijatým rizikem (přihlášení heslem, křehké selektory), ne způsob
obcházení ochran Etsy. Schvalovací brány vynucují funkce balíčku
`manager/` a GUI: zveřejnění (aktivace) z GUI projde publikační bránou
`manager.publication.assert_can_publish` (úplná licenční evidence +
schválení publikace majitelem; bez záznamu v databázi se odmítne)
a mazání produktu evidovaného v databázi vyžaduje schválení typu
deletion. Brány ověřují i přímé API cesty v `automation/etsy_api.py`
(aktivace, mazání draftu, změna ceny, draft evidovaného produktu;
neevidovaná položka projde s varováním, nečitelná databáze blokuje).
Schválení platí 30 dní a je jednorázové. Selenium fallback publikaci
neumí: `publish_listings: true` se odmítne před spuštěním prohlížeče
a ukládá se vždy jen koncept (bod 94); CSV má výchozí `state=draft`.
Brány Etsy API jsou fail-closed (bod 95): vytvoření draftu vyžaduje
SKU a whitelist polí (bez `state`), chybějící databáze při existujícím
skladu/registru akce blokuje a brána platí i pro upload obrázků/souborů.
O schváleních rozhoduje jen majitel v GUI. Licenční brána ověřuje
obsah evidence (bod 96): proof soubor musí existovat, `allowed_use`
musí být povolená hodnota pro komerční prodej a doklad musí být
vázaný na konkrétní assety (`covered_assets`); publikaci blokují
i nenahrané digitální soubory, neplatná cena a nesplněný readiness
checklist. Retry ne-idempotentních POSTů nevytváří duplicitní
drafty (bod 97) a obnova tokenů běží pod mezprocesovým zámkem
(bod 98). GUI i MCP sdílejí cesty skladu/fronty z nastavení bez
restartu (bod 102); MCP aktivace jde stejnou cestou jako GUI
a dry-run draftu/aktivace je plná předkontrola s blokery (bod 103).
POST akce GUI chrání CSRF token vedle kontroly Host/Origin.
Co čeká na majitele, eviduje `vyvoj.md` jako manuální body (mimo jiné
zneplatnění uniklého klíče, rotace údajů a živá ověření na Etsy).

---

## 📝 Poznámky

- **Kvalita tisku**: Generátor automaticky vytváří soubory s vysokým rozlišením (300 DPI) vhodné pro velkoformátový tisk
- **Mockupy**: Šablony se nacházejí v `automation/1_Mockup_Sablony`. Jejich koordináty i licenční evidenci pro vytváření produktů lze ladit v GUI editoru šablon (`/mockups/editor`, bod 143); starý kalibrační server byl odstraněn (bod 93)
- **Konfigurace**: Hlavní konfigurace je v `config.json` (Selenium) a `.env` (Auto Etsy)

---

## 📜 Licence

MIT License

## Mapa modulů a pravidla pro agenty

- Mapa modulů (produkty, mockupy, SEO, objednávky a účetní export, GUI,
  MCP server, autonomní nástroje): [docs/mapa-modulu.md](./docs/mapa-modulu.md)
- Příkazy pro spuštění/testy a bezpečnostní pravidla: [AGENTS.md](./AGENTS.md)
- Rozhodnutí o uzavřeném PR #2: [docs/rozhodnuti-pr2.md](./docs/rozhodnuti-pr2.md)
