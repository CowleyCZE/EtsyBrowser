# Audit pokrytí úkonů: oficiální Etsy API vs. Selenium (body 58–61)

Datum: 2026-12-12, lokálně bez pushe. Rozhodnutí bodu 13: oficiální API je
hlavní cesta, Selenium jen omezený fallback s plánem útlumu.

## Tabulka pokrytí (bod 58)

| Úkon | Cesta | Kde v kódu | Poznámka |
| --- | --- | --- | --- |
| Přihlášení / autorizace | API | OAuth PKCE (`oauth/`, `EtsyClient.refresh_access_token`) | Selenium login zůstává jen ve fallbacku |
| Vytvoření draftu listingu | API | `EtsyClient.create_listing` | Ověřeno živě 2026-12-06 |
| Nahrání obrázků | API | `EtsyClient.upload_listing_image` | Ověřeno 8/8 |
| Nahrání digitálních souborů | API | `EtsyClient.upload_listing_file` | Velký ZIP čeká na ověření (bod 17) |
| Seznam souborů listingu | API | `EtsyClient.get_listing_files` | |
| Úprava názvu/popisu/tagů/ceny/kategorie | API | `EtsyClient.update_listing` (bod 59) | Offline testováno, živě neověřeno |
| Publikace / skrytí (stav) | API | `EtsyClient.update_listing_state` | Aktivace čeká na ověření (bod 18) a bránu bodu 57 |
| Smazání draftu | API | `EtsyClient.delete_draft_listing` | |
| Čtení listingů obchodu | API | `EtsyClient.get_shop_listings`, `get_listing` | |
| Taxonomie / kategorie | API | `EtsyClient.get_taxonomy_nodes`, `find_taxonomy_id` | |
| Objednávky a statistiky | API? | — | Oprávnění aplikace neověřeno (bod 3) |
| Hromadný upload z CSV | API (složením výše uvedeného) | GUI/API tok | Selenium bulk upload je výjimka níže |
| Zjištění selektorů formuláře | ručně | `src/selector_recorder.py` | Jen pro údržbu fallbacku (bod 61) |

Každý běžný úkon má cestu API; žádný běžný tok Selenium nevyžaduje
(bod 59). Zbývající nejistoty jsou manuální body 3 (oprávnění pro
objednávky/statistiky), 17 (velký ZIP) a 18 (aktivace draftu).

## Výjimky a přijaté riziko (bod 60)

Selenium fallback (`src/uploader.py`) zůstává jen pro případ, že API
cesta pro konkrétní úkon selže nebo není dostupná. Podmínky:

- **Žádné stealth chování.** `selenium-stealth` odstraněn z kódu i
  `requirements.txt`; žádný přepis user agenta, žádné
  `--disable-blink-features=AutomationControlled`, žádné náhodné
  „lidské“ pauzy ani pohyby myši (`src/browser_utils.py`,
  `src/selector_recorder.py`). Automatizace se před Etsy neskrývá.
- **Měření využití.** Každé skutečné spuštění fallbacku (ne dry-run)
  se zapisuje do `logs/selenium_fallback_usage.jsonl` přes
  `src/fallback_log.py` včetně důvodu; souhrn dává
  `fallback_usage_summary()`. Rozhodnutí o úplném vyřazení se udělá
  podle těchto dat po ověření bodů 17 a 18.
- **Publikace přes fallback:** publikační brána (licenční evidence
  a schválení majitele, `manager/publication.py`, bod 57) je kódem
  vynucená v GUI aktivaci a ve funkcích `manager/`. Samotný Selenium
  uploader s `publish_listings: true` ani přímé volání Etsy API mimo
  GUI bránu technicky neověřují – kód tedy negarantuje bránu pro
  všechny cesty a takové použití bez výslovného potvrzení majitele
  pravidla projektu zakazují. Skutečné použití fallbacku (bulk
  i single režim, ne dry-run) se měří přes `record_fallback_use`.

Přijaté riziko: fallback používá přihlášení heslem v prohlížeči a
křehké selektory; proto není hlavní cestou a jeho použití se měří.

## Selektory (bod 61)

`src/selectors.json` je prázdný (všechny hodnoty `""`); uploader proto
jede na výchozí selektory v `src/uploader.py`. Vyplnění reálnými
selektory přes Selector Recorder vyžaduje živé přihlášení majitele na
Etsy, takže bod 61 zůstává rozpracovaný `[~]` do té doby. Dry-run
uploaderu (validace CSV bez prohlížeče) funguje i bez selektorů.
