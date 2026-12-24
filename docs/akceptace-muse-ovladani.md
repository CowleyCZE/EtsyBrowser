# Akceptace kompletního ovládání Muse (bod 119)

Scénář ověřuje, že Muse ovládá celý tok EtsyBrowseru jen přes MCP
nástroje, bez klikání v GUI. Výjimky majitele zůstávají: rozhodování
schválení (GUI `/manager` → Schválení), OAuth přihlášení Etsy a
zadávání tajných hodnot (klíče jen lokálně do `.env`).

Automatizovaná verze scénáře s mocky běží v testech
(`tests/test_audit_batch_117_119.py`, celý tok v dočasném prostředí,
nic živého). První živý běh proběhl částečně 2026-12-22 (kroky 1, 4,
8–14). Druhý živý běh pilotního bundle bodu 129 proběhl
2026-12-23/24 a doplnil výzkum, výrobu přímým generováním, mockupy,
delivery URL i licenční evidenci; body 119, 122 a 129 jsou tím
uzavřené.

## Předpoklady živého běhu

- Notebook na aktuálním `main`, služby `etsybrowser-mcp` a
  `etsybrowser-gui` běží, Tailscale Serve vystavuje jen `/mcp`.
- Muse má write klíč (R+W+X); destruktivní nástroje nejsou potřeba.
- Pro krok draftu: produkt s úplnou licenční evidencí a schválení
  majitele v GUI. **Nic se nepublikuje ani neaktivuje** — draft
  zůstává draftem, dokud majitel výslovně neschválí publikaci.
- Generování spotřebovává kvótu AI služeb; téma a rozsah schvaluje
  majitel předem.

## Scénář krok za krokem

| # | Krok | Nástroj(e) | Očekávaný výsledek |
|---|---|---|---|
| 1 | Health | `etsybrowser_health` | `ok=true`, aktuální commit, 192 viditelných nástrojů pro write scope, brány vynucené, DB integrita OK |
| 2 | Import výzkumu | `research_prompt`, `research_import` | výzkum uložený, vrácené `research_id` |
| 3 | Výroba bundle | `research_build_bundle` (dry-run, pak živě), `jobs_get`/`job_result` | úloha doběhne, bundle ve skladu vč. mockupů a SEO |
| 4 | Přenos souboru | `file_upload_begin`/`file_upload_chunk`/`file_upload_commit`, `file_download`, `file_preview` | obrázek z Muse ve frontě, hash sedí; mockup stažený zpět bez GUI a bez Drive |
| 5 | Mockupy | `mockup_render_source`, `mockup_save_source_to_product` | mockup z explicitního zdroje uložený k produktu |
| 6 | Delivery URL | `product_delivery_url_set` | odkaz ke stažení plných souborů nastavený bez GUI |
| 7 | Licenční evidence | `manager_license_evidence_add`, `manager_license_evidence_verify` | evidence založená i ověřená jen přes MCP, `complete=true` |
| 8 | Žádost o schválení | `manager_request_approval`, `manager_pending_approvals` | žádost čeká; majitel rozhodne v GUI (výjimka majitele) |
| 9 | Draft dry-run | `start_etsy_draft` s `dry_run=true` | plán bez blockerů + `confirm_token`; bez schválení/licence dry-run blokery hlásí |
| 10 | Draft živě | `start_etsy_draft` s `confirm_token` po schválení majitele | draft na Etsy vytvořený, **nepublikovaný**; `listing_id` zaznamenané |
| 11 | Sync | `start_etsy_sync`, `jobs_get` | lokální evidence srovnaná s Etsy |
| 12 | Analytika a report | `manager_analytics_dashboard`, `manager_weekly_report` | KPI a týdenní report vrácené |
| 13 | Záloha | `manager_backup_database`, `manager_backup_verify` | záloha vytvořená a ověřená |
| 14 | Vzdálená aktualizace (volitelně) | `etsybrowser_system_update` dry-run | aktuální/dostupné commity; živě jen na výslovný pokyn majitele |

## Záznam živého běhu

Vyplní se při živém běhu; každý krok výsledek a důkaz (job_id,
listing_id, commit), žádné tajemství.

| # | Krok | Datum a čas | Výsledek | Důkaz / poznámka |
|---|---|---|---|---|
| 1 | Health | 2026-12-22 14:12 | OK | commit ae05483, 162 nástrojů, write scope |
| 2 | Import výzkumu | | | |
| 3 | Výroba bundle | | | |
| 4 | Přenos souboru | 2026-12-22 13:47 | OK | chunk upload do imports/muse-test, download shoda SHA-256 |
| 5 | Mockupy | | | |
| 6 | Delivery URL | | | |
| 7 | Licenční evidence | | | |
| 8 | Žádost o schválení | 2026-12-22 14:17 | OK | žádost č. 1 (publication, listings/1), majitel schválil v GUI 14:21; předtím oprava 582c129 zpřístupnila interní ID v overview |
| 9 | Draft dry-run | 2026-12-22 14:14 | OK | Melnik: před schválením jediný bloker schválení, po schválení ready bez blockerů |
| 10 | Draft živě | 2026-12-22 14:22 | OK | listing_id 4646215119, stav draft, 5,90 EUR, množství 999, 8 obrázků + digitální soubory, job 261222-142208-120b6232a4d7; nepublikováno |
| 11 | Sync | 2026-12-22 14:22 | OK | job 261222-142249-885623cd6b17; Etsy 5 listingů, 4 spárované, remote-only aktivní 4644057214, neověřené vazby hlášeny |
| 12 | Analytika a report | 2026-12-22 14:12 | OK | KPI + týdenní report vrácené, objednávky 0, návštěvnost neznámá |
| 13 | Záloha | 2026-12-22 14:12 | OK | manager-20261222-141256.db, verify integrita OK |
| 14 | Vzdálená aktualizace | 2026-12-22 14:06 a 14:17 | OK | 8a265fe→ae05483 a ae05483→582c129, restart + health OK |

### Druhý živý běh — pilotní bundle bodu 129 (2026-12-23/24)

Produkt `SP-261223-01-B` JapandiBotanicalTrio (product_id 11,
7,90 EUR). Majitel schválil téma, prompty i generování za
4 395,96 neuronu a výběr kandidátů výslovně delegoval slovy
„Vyber ty“; vybráni E2/M1/F4 (candidate_id 2/7/16), kontroly
značek/postav/textu/podobnosti `pass`.

| # | Krok | Datum a čas | Výsledek | Důkaz / poznámka |
|---|---|---|---|---|
| 1 | Health | 2026-12-24 01:29 | OK | commit 82d4af5, DB v13 integrita OK, GUI 8080 identity-verified, 192 nástrojů, úlohy 0, brány vynucené |
| 2 | Výzkum | 2026-12-23 | OK | použit evidovaný výzkum `261123-054714-Japandi-minimalist-botanicals` (3 obrázky, doporučená cena 7,90 EUR); téma schválil majitel |
| 3 | Výroba bundle | 2026-12-23 | OK | 18 Cloudflare kandidátů přesným modelem `@cf/black-forest-labs/flux-2-klein-4b`, ledger 4 395,96/8 000 neuronů; kompozice 3 posterů, 15 tiskových JPG. Real-ESRGAN dal poškozené výstupy/timeout, proto poctivě označený Lanczos a vizuální QC |
| 4 | Přenos souboru | 2026-12-23 | OK | společný ZIP 66 981 425 B přenesený po chuncích, SHA-256 `63e36952e14d3006822454cb703318055d8b3c7b8267c66acfb5bd90ac5060b9` shodný, 15 JPG, integrita ZIP OK |
| 5 | Mockupy | 2026-12-23 | OK | 12 marketingových obrázků (main/detail/světlý pokoj/tmavý pokoj pro každý poster), vlastní syntetické scény, vizuálně ověřené |
| 6 | Delivery URL | 2026-12-24 01:26 | OK | ZIP na Google Drive `Projekty/EtsyBrowser`, kdokoli s odkazem jen čtení; URL vložená přes `product_delivery_url_set`, preview ready, 12 obrázků, issues prázdné |
| 7 | Licenční evidence | 2026-12-23/24 | OK | verify `complete=true`, 10/10 platných záznamů, provenance úplná, `hash_coverage_complete=true`, AI disclosure v popisu |
| 8 | Žádost o schválení | 2026-12-24 01:26–01:28 | OK | žádost č. 3 (publication, listings/11) jen pro nepublikovaný draft; majitel schválil v GUI |
| 9 | Draft dry-run | 2026-12-24 01:26 a 01:29 | OK | před schválením jediný bloker schválení majitele; po schválení ready bez blockerů |
| 10 | Draft živě | 2026-12-24 01:29 | OK | listing_id 4647407078, stav draft, 7,90 EUR, 12 obrázků, job 261224-012917-ab70cd88a6cc; nepublikováno |
| 11 | Sync | 2026-12-24 01:30 | OK | job 261224-013001-951ef12e3d30; lokálně 7, Etsy 7, matched 7, remote-only prázdné, unverified prázdné; vazba pilotu ověřená zdrojem etsy_sync; sklad 7/7 zdravý |
| 12 | Analytika a report | 2026-12-24 01:31 | OK | dashboard i report za 2026-11-23–2026-12-22: visits 7, views 6, favorites 0, orders 0, revenue 0 EUR; přesný snapshot |
| 13 | Záloha | 2026-12-24 01:31–01:32 | OK | DB záloha `manager-20261224-013224.db` verify integrita OK schéma v13; cloud balíček `etsybrowser-zaloha-20261224-003104.zip.enc`, 274 souborů, 900 902 244 B, SHA-256 `536882f499d0defc39a15dc83b58595ffca0bed265592f706416fc46d95ce448`, vzdálená velikost/hash ověřeny; test obnovy na kopii úspěšný 2026-12-22 pro předchozí balíček, soukromý klíč zůstává výjimkou majitele |
| 14 | Vzdálená aktualizace | 2026-12-22 | OK | ověřena v prvním běhu; v pilotu nebyla potřeba |

## Kritéria splnění

- Všechny kroky 1–13 proběhly jen přes MCP nástroje; GUI použité
  jen pro rozhodnutí schválení majitelem.
- Tabulka pokrytí `docs/mcp-pokryti-gui.md` bez prázdných řádků:
  každá funkce má nástroj, nebo zdokumentovanou výjimku majitele.
- Nic nebylo publikováno, aktivováno ani smazáno bez schválení
  a úplné licenční evidence.
