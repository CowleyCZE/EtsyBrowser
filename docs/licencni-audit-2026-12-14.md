# Licenční audit a inventář skladu — 14. prosince 2026

Zdroje: import z GUI majitele 14. 12. 2026 (5 produktů, 171 souborů,
3 výzkumy, 0 nesrovnalostí), `docs/analyza-body-1-6_2026-12-12.md`,
`data/mockup_templates.json`, `data/prompts.json` a kód generování
(`automation/super_robot.py`). Lokální sklad ani živé Etsy nebyly při
tomto auditu prohlíženy; co není doložené, je výslovně **neověřeno**.
Licence se nevymýšlejí: bez evidence se produkt nepublikuje
(publikační brána bodu 57 vyžaduje úplný záznam v `licenses_assets`).

## Závěr

- **Licenčně ověřených produktů: 0 z 5.** U žádného produktu není
  v repozitáři ani v importním reportu doklad o původu obrázků,
  podmínkách AI generování, fontech ani mockup šablonách.
- **Licenčně neověřených produktů: 5 z 5** (tabulka níže). Žádný
  z nich se nemá publikovat, dokud majitel nedoloží položky
  z kontrolního seznamu a evidence se nezapíše do `licenses_assets`.
- **Mockup šablony: 13 z 13 neověřených** (původ PNG podkladů není
  zdokumentován).
- Vazby na Etsy (listing_id z metadat) jsou navíc **neověřené
  a podezřele sekvenční** (viz níže); audit proto nepočítá ani
  s tím, že drafty na Etsy skutečně existují.

## Inventář a baseline (evidence pro body 1 a 5 vyvoj.md)

Import z GUI majitele 14. 12. 2026:

| Ukazatel | Hodnota |
| --- | --- |
| Produkty v lokálním skladu | 5 (1 single, 4 bundly) |
| Soubory produktů | 171 |
| Uložené výzkumy | 3 |
| Nesrovnalosti importu | 0 |
| Ceny | 5,90–14,90 EUR, průměr 10,14 EUR |
| Neúplné produkty | 2 (importní report neuvádí, které) |
| Publikované listingy (baseline) | 0 |
| Drafty podle lokálních metadat | 5, ale vazby neověřené (viz níže) |

| SKU | Produkt | Typ | listing_id v metadatech | Stav vazby |
| --- | --- | --- | --- | --- |
| SP-261123-02-S | Melnik Castle | single | 4541234567 | neověřená |
| SP-261125-02-B | Bohemian Forest Mist | bundle | 4541234568 | neověřená |
| SP-261125-03-B | Japandi Calm | bundle | 4541234569 | neověřená |
| SP-261128-04-B | Winter Botanical | bundle | 4541234570 | neověřená |
| SP-261128-05-B | Vintage Herb Garden | bundle | 4541234571 | neověřená |

Původ ID: hodnoty nejsou v kódu, seedu ani repozitáři; importer je
četl z `etsy.listing_id` v `listing_data.json` lokálního skladu
majitele. Tvoří souvislou řadu 4541234567–4541234571, což u ID
přidělovaných Etsy napříč celým tržištěm vypadá jako zástupná/
vymyšlená ID. Synchronizace 12. 12. 2026 u Melníka, 02-B a 04-B
hlásila „lokálně draft, na Etsy nenalezeno“ a sklad/detail Melníka
ukazoval „nový“ bez listing ID a nabízel nahrání draftu. Od této
změny kód vazby z metadat označuje jako neověřené
(`link_source='metadata_import'`, migrace v8), sekvenční řadu
3+ ID hlásí v importním reportu, neověřená vazba dál blokuje
duplicitní nahrání a ověřit ji smí jen synchronizace, která
listing na Etsy najde, nebo skutečné vytvoření draftu přes API.
Baseline proto zní: **0 publikovaných z 5 evidovaných draftů,
jejichž existence na Etsy není ověřená.**

Zbývá doložit/ověřit: skutečná ID draftů na Etsy (nebo potvrzení,
že žádné drafty neexistují a zástupná ID se z metadat odstraní),
které 2 produkty jsou neúplné a proč, a download odkazy bundlů.

## Produkty — co je doložené a co ne

Společné pro všech 5 produktů:

- Doložené: existence složky, souborů a metadat v lokálním skladu
  (import 14. 12. 2026), SKU, název, cena v uvedeném rozsahu.
- Kód generování umí obrázky přes Pollinations (model Flux)
  a texty/prompty přes Groq, ale **u žádného z 5 produktů není
  doloženo**, že právě tak vznikl: chybí prompt, seed, datum,
  model/verze, účet/tarif a podmínky služby platné v době
  generování (zejména právo komerčního prodeje výstupů).
- `data/prompts.json` obsahuje 5 bundle témat (Cozy-Core dětské
  plakáty, Gingham & Two-Tone vzory, Retro 90s Doodle abeceda,
  Glam Cocktail Bar, Frame TV Art), která **neodpovídají názvům
  5 auditovaných produktů**; jako evidence původu těchto produktů
  proto použít nejdou.
- Fonty: přehledová koláž bundlu (`create_bundle_overview`) kreslí
  popisek fontem DejaVuSans-Bold, na Windows Arial Bold, jinak
  výchozím fontem Pillow. Který font se u kterého produktu skutečně
  použil a doklad o jeho licenci pro komerční použití v prodávaných
  souborech/marketingových obrázcích chybí. Text případně
  vygenerovaný uvnitř AI obrázků nemá evidenci vůbec.
- Mockupy produktů vznikají vkládáním díla do šablon
  z `automation/1_Mockup_Sablony/` (viz níže); bez původu šablon
  jsou i marketingové obrázky licenčně neověřené.
- V databázi řídicí vrstvy zatím není pro tyto produkty žádný
  záznam v `licenses_assets` doložený tímto auditem.

| SKU | Produkt | Licence | Co konkrétně chybí |
| --- | --- | --- | --- |
| SP-261123-02-S | Melnik Castle | neověřeno | původ obrázku (AI/vlastní/foto), u AI podmínky generování; ověřit, že nejde o cizí fotografii/ dílo a že zobrazení zámku nezasahuje do práv třetích osob; fonty; mockup šablona |
| SP-261125-02-B | Bohemian Forest Mist | neověřeno | původ každého obrázku sady + podmínky AI generování; fonty; mockup šablony; download odkaz bundlu |
| SP-261125-03-B | Japandi Calm | neověřeno | původ každého obrázku sady + podmínky AI generování; fonty; mockup šablony; download odkaz bundlu |
| SP-261128-04-B | Winter Botanical | neověřeno | původ každého obrázku sady + podmínky AI generování; fonty; mockup šablony; download odkaz bundlu |
| SP-261128-05-B | Vintage Herb Garden | neověřeno | původ každého obrázku sady (u „vintage“ motivů zvlášť ověřit, že nejde o převzaté historické ilustrace bez doloženého volného užití) + podmínky AI generování; fonty; mockup šablony; download odkaz bundlu |

## Mockup šablony

`data/mockup_templates.json` definuje 13 šablon ve 3 kategoriích
(Obyčejný byt 5, Střední třída 4, Luxusní sídlo 4); PNG podklady
`sablona_byt_*.png`, `sablona_stredni_*.png` a `sablona_luxus_*.png`
jsou v `automation/1_Mockup_Sablony/`. V repozitáři není žádný
doklad, odkud podklady pocházejí (vlastní foto/render, stock,
AI generování, koupená šablona), ani licence pro komerční
marketingové použití na Etsy. **Všech 13 šablon je licenčně
neověřených** a mockupy z nich se nemají používat v publikovaných
listinzích, dokud majitel původ nedoloží, nebo šablony nenahradí
doloženými.

## Co přesně musí majitel doložit

Pro každý z 5 produktů (a zvlášť pro každou šablonu, pokud se má
dál používat):

1. **Původ obrázků**: vlastní tvorba / AI generování / externí
   asset; u bundlu pro každý obrázek sady zvlášť.
2. **U AI generování**: služba a model, datum generování, prompt
   (a seed, je-li znám), účet/tarif a znění podmínek platné
   v době generování dokládající právo výstup komerčně prodávat
   (uložit kopii/odkaz jako důkaz, ne jen vzpomínku).
3. **U externích assetů**: zdroj, autor, název licence, doklad
   o koupi/stažení a rozsah povoleného použití (komerční prodej
   digitálních souborů, úpravy, redistribuce v bundlu).
4. **Fonty**: název každého použitého fontu (včetně popisku koláže
   a textu v obrázcích) a jeho licence pro komerční použití.
5. **Mockup šablony**: původ každé použité šablony a licence pro
   marketingové použití; jinak šablonu nahradit doloženou
   a mockupy přegenerovat.
6. **Práva třetích osob**: potvrzení, že motiv neobsahuje cizí
   dílo, značku, postavu ani fotografii bez práv (u Melníka
   a vintage motivů výslovně).

Evidence se zapíše do `licenses_assets` (pole `source`, `author`,
`license`, `proof_path`, `allowed_use`, `restrictions`); teprve
úplný záznam + schválení majitele pustí produkt publikační bránou.
Do té doby platí: **nepublikovat, nenahrávat znovu** (i kvůli
neověřeným vazbám výše).

---

## Doplňek 17. 12. 2026 — souborový skén dokladů a fontů (AI, offline)

Automatický průchod skladu a kódu doplňuje audit o konkrétní nálezy:

- **Ve skladu není žádný soubor s licenčním názvem** (license/credits/readme/font)
  v žádné z 171 souborů 5 produktů — doklady musí majitel dodat zvenčí,
  ve skladu je nenajde.
- **Fonty v kódu** (`automation/super_robot.py`, `_load_font`, ř. 984):
  1. `DejaVuSans-Bold.ttf` — primární volba (Linux/macOS cesty); licence
     permissive (Bitstream Vera / Public Domain style), komerční použití OK.
  2. `C:\Windows\Fonts\arialbd.ttf` — fallback na Windows. Arial je komerční
     font Microsoftu; vykreslování textu do obrázků určených k prodeji je
     právně šedá zóna. Doporučení: na Windows zajistit, že DejaVu (nebo jiný
     volně licencovaný font) je dostupný dřív, než se fallback na Arial
     usedne — např. distribuce DejaVuSans-Bold.ttf v repozitáři/skladu a
     přidání jeho cesty na první místo.
- **Mockup šablony** (`automation/1_Mockup_Sablony/`, 13 PNG) — původ
  stále nedoložený (odkaz na nákup/licenci doplní majitel).

Závěr bodu 6 se nemění: licenčně ověřeno nadále 0 z 5 produktů a 0 z 13
šablon; publikace zůstává zablokovaná do doložení.
