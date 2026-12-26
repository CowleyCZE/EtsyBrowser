# Rozhodnutí o uzavřeném PR #2 (audit ETS-01, 26. 12. 2026)

PR #2 „fix(P2): fallback SEO bundlu (B-10), uklid legacy uploaderu (GUI-11),
verifikace testu" (větev `vibe/b10-seo-uploader-cleanup-b4db10`, 6 commitů,
19 souborů, +1007/−897) je **uzavřený a nesloučený** (ověřeno 26. 12. 2026,
base `e316eb8`, head `7302315`, uzavřen 25. 12. 2026, mergeable_state dirty).

## Rozhodnutí: nic z PR #2 se znovu nepřebírá

Porovnání diffu PR #2 s aktuální hlavní větví (`main` = `c373b9c`) ukázalo,
že všechny podstatné části už byly převzaty jinou cestou a dál rozvinuty
(main je o desítky bodů dál — MCP server, autonomie body 135–144):

| Část PR #2 | Stav na main (důkaz) |
|---|---|
| B-10 fallback SEO bundlu (retry Groq, tagy z tématu, `seo_generated: false`, blokace v GUI náhledu) | Přítomno: `seo_generated` v `automation/super_robot.py`, `gui/products.py`, `gui/templates/product.html`; testy `tests/test_delivery_and_seo.py`, `tests/test_bundle_from_research.py` (komentář „B-10") |
| GUI-11 úklid legacy uploaderu (`_upload_single_product_legacy`, `_login_legacy`, `_choose_category_legacy` a pomocníci) | Hotovo: vyhledávání `_upload_single_product_legacy` i `_login_legacy` na main vrací 0 nálezů; sloupec `digital_files` je v `products.csv` i `src/uploader.py` |
| Nastavení cest ke složkám (config paths, GUI-3) | Přítomno a rozšířeno: `gui/core.py:apply_paths`, `automation/super_robot.py:_apply_paths`, sjednocení GUI+MCP (bod 102) |
| Výběr výrobních velikostí z configu (S-7), varování při ořezu >30 % | Přítomno: `src/print_sizes.py`, `crop_loss` v `automation/super_robot.py`, `manager/composition.py`, testy |
| Fronta: miniatury, mazání, drag&drop (S-9/GUI-7/8) | Přítomno: `queue_thumbnail` v `gui/app.py`/`gui/tasks.py` (+ MCP nástroje) |
| Mockup z fronty/skladu + uložení k produktu (GUI-8) | Přítomno: stránka Mockupy umí obrázek z fronty `_To_Edit` i ze skladu a uložení do `02_Marketing_Assets` (README), navíc šablony editoru (bod 143) |
| Generování CSV ze skladu (GUI-11), `digital_files` | Přítomno: `gui/csvtools.py`, `digital_files` v `gui/csvtools.py`/`products.csv` |
| Úklid `data/mereni.html` a `run_config_server` (GUI-9) | `run_config_server` už v kódu není (jen zmínky v todo/dokumentaci/testech). `data/mereni.html` na main stále existuje — viz níže |
| Úpravy `opravy-todo.md` z PR #2 | Překonané: todo se od té doby mnohokrát přepsalo, body B-10/GUI-11 nejsou otevřené |

Názvy funkcí se místy liší (např. `apply_paths` → `_apply_paths`,
`generate_queue_thumb` → `queue_thumbnail`), funkcionalita ale na main je,
včetně testů. Znovupřevzetí diffu by vrátilo starší podobu kódu a kolidovalo
s pozdějšími body.

## Jediný zbytek: `data/mereni.html`

Soubor, který PR #2 mazal, na main stále je. V tomto PR se nemaže: audit
ETS-01 řeší osud PR #2 a minimální rozsah změn; zda je `mereni.html` stále
potřebný (odkazují na něj jen archiv/todo/vývoj/test akceptace), má rozhodnout
majitel v samostatné položce.

## Závěr

PR #2 zůstává uzavřený bez sloučení; jeho obsah je na main převzatý jinou
cestou. Tento dokument je záznam rozhodnutí, aby se PR #2 znovu neotevíral
bez nového důvodu.
