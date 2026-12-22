# EtsyBrowser - Instalace

Lokální EtsyBrowser + řídicí vrstva AI Etsy Manager. Hlavní cesta na Etsy
je oficiální API; Selenium je jen omezený fallback bez stealth chování.

## Požadavky

| Požadavek | Verze |
|-----------|-------|
| Python | 3.11+ (3.10 EOL, viz docs/aktualizace-zavislosti.md) |
| Google Chrome | jen pro Selenium fallback / Selector Recorder |
| pip | Aktuální |

## Kroky instalace

### 1. Stažení projektu

```bash
git clone https://github.com/CowleyCZE/EtsyBrowser.git
cd EtsyBrowser
```

### 2. Instalace a spuštění GUI

Nejjednodušší cesta vytvoří `.venv`, nainstaluje závislosti a spustí GUI:

```bash
bash start.sh
```

Pak otevřete `http://127.0.0.1:8080` (port lze změnit přes `GUI_PORT`;
při obsazení se zvolí další volný). Ruční instalace:

```bash
pip install -r requirements.txt
python -m gui
```

Závislosti zahrnují FastAPI/Uvicorn/Jinja2 pro GUI, Selenium a
webdriver-manager jen pro fallback, pandas/Pillow/NumPy, Groq SDK,
requests a python-dotenv. Žádná stealth knihovna se neinstaluje ani
nepoužívá. SQLite je součástí standardní knihovny Pythonu.

### 3. Konfigurace

Klíče nastavte na stránce **Nastavení** v GUI, nebo lokálně v `.env`
(vzor `.env.example`): `GROQ_API_KEY`, `POLLINATIONS_API_KEY`,
`ETSY_API_KEY`, `ETSY_SHOP_ID`, `ETSY_ACCESS_TOKEN`, volitelně
`ETSY_TAXONOMY_ID`, volitelně `POLLINATIONS_MODEL` (kanonické ID modelu,
prázdné = `black-forest-labs/flux.1-schnell`) a `POLLINATIONS_SEED`.
OAuth údaje patří do `oauth/.env`. Tajemství nikdy
necommitujte a neukládejte do databáze řídicí vrstvy.

Volitelná záloha textových úloh (SEO texty, průzkum, prompty) při výpadku
či limitu Groqu: vytvořte bezplatný účet na openrouter.ai a v nastavení
klíčů API klíč jen pro EtsyBrowser; hodnotu vložte lokálně jako
`OPENROUTER_API_KEY` do `.env` (nebo přes Nastavení v GUI) a nikam ji
neposílejte. Nekupujte kredity a nezapínejte automatické dobíjení —
záloha počítá s limitem free modelů 20 požadavků/min a 50/den bez nákupu
(ověřeno 21. 12. 2026). V nastavení soukromí účtu zakažte poskytovatele
trénující na datech i pro free modely a nechte vypnuté sdílení
vstupů/výstupů. Model a zapnutí se řídí sekcí `openrouter`
(`enabled`, `model`, `timeout`) v `config.json`; povolený je jen model
končící `:free` (výchozí `google/gemma-4-31b-it:free`). Aktivaci ověřte
na stránce Diagnostika (kontrola klíče a zbývající denní limit) a jedním
skutečným dotazem nanečisto.

`config.json` je lokální soubor mimo git; vytvořte ho z
`config.example.json` a vyplňte jen potřebné údaje:

```json
{
  "etsy_url": "https://www.etsy.com/your/shops/NAZEV_VASHOBCHODU/manage",
  "email": "vas_email@email.com",
  "password": "vase_heslo",
  "headless": false,
  "delay_min": 2,
  "delay_max": 10,
  "max_products_per_hour": 50,
  "csv_file": "products.csv"
}
```

| Parametr | Popis |
|----------|-------|
| `etsy_url` | URL vašeho obchodu na Etsy |
| `email` | Email účtu Etsy |
| `password` | Heslo účtu Etsy |
| `headless` | `true` = bez GUI, `false` = s GUI (doporučeno) |
| `delay_min` | Dolní mez zdvořilostní pauzy fallbacku (sekundy) |
| `delay_max` | Horní mez v konfiguraci; napodobování člověka se nepoužívá |
| `max_products_per_hour` | Maximální počet produktů za hodinu |
| `csv_file` | Cesta k CSV souboru s produkty |

### 4. Příprava produktů

#### Formát CSV souboru

Vytvořte nebo upravte soubor `products.csv`:

```csv
title,description,price,tags,category_path,image_paths,shop_section_id
"Název produktu","<b>Popis</b> ve formátu HTML",12.99,"tag1,tag2,tag3","Art&Collectibles:Prints:DigitalPrints","./images/foto1.jpg;./images/foto2.jpg","Sekce obchodu"
```

| Sloupec | Povinný | Popis |
|---------|---------|-------|
| `title` | Ano | Název produktu |
| `description` | Ano | Popis (HTML formátování povoleno) |
| `price` | Ano | Cena v USD |
| `tags` | Ano | Štítky oddělené čárkami (max 13) |
| `category_path` | Doporučeno | Cesta ke kategorii |
| `image_paths` | Doporučeno | Cesty k obrázkům oddělené středníkem |
| `shop_section_id` | Volitelně | Sekce obchodu |

#### Příprava obrázků

1. Vytvořte složku `images/`
2. Vložte obrázky produktů (JPG, PNG)
3. V CSV odkazujte na obrázky relativní cestou

### 5. Konfigurace selektorů (volitelné)

#### Automatická konfigurace

Spusťte Selector Recorder pro automatickou detekci elementů:

```bash
python src/selector_recorder.py \
  --url "https://www.etsy.com/your/shops/NAZEV/listings/new" \
  --mode both
```

Více v sekci [Selector Recorder](./manual.md#selector-recorder).

---

## Ověření instalace

Offline testy a lint (nesmí volat živá API):

```bash
python -m pytest tests
ruff check . --select E9,F63,F7,F82
```

Validace CSV bez prohlížeče a bez nahrávání:

```bash
python -m src.uploader --mode bulk --dry-run
```

Databáze řídicí vrstvy vznikne importem/migrací funkcemi balíčku
`manager/` jako `data/manager.db` (nebo cesta z `MANAGER_DB_PATH`);
přehledy jsou na `/manager`, `/manager/opportunities`,
`/manager/approvals` (schvalovací akce), `/manager/analytics`
(včetně importu CSV exportů) a provozní monitoring na
`/manager/monitoring`
(offline kontroly databáze, záloh, disku a přítomnosti klíčů; klíče se
hledají v prostředí i v `.env` / `oauth/.env`). Zálohy: [docs/zalohovani-databaze.md](./docs/zalohovani-databaze.md).

---

## Řešení problémů při instalaci

### "command not found: pip"

```bash
# Windows
py -m pip install -r requirements.txt

# Linux/Mac
python3 -m pip install -r requirements.txt
```

### ChromeDriver chyba

```bash
# Automatická instalace
pip install webdriver-manager
```

### Import chyby

```bash
# Aktualizujte pip
pip install --upgrade pip
```

---

## Další kroky

Po úspěšné instalaci pokračujte do [manuálu](./manual.md). Stav vývoje a
manuální body pro majitele eviduje [vyvoj.md](./vyvoj.md).
