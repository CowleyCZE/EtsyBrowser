# Akceptace kompletního ovládání Muse (bod 119)

Scénář ověřuje, že Muse ovládá celý tok EtsyBrowseru jen přes MCP
nástroje, bez klikání v GUI. Výjimky majitele zůstávají: rozhodování
schválení (GUI `/manager` → Schválení), OAuth přihlášení Etsy a
zadávání tajných hodnot (klíče jen lokálně do `.env`).

Automatizovaná verze scénáře s mocky běží v testech
(`tests/test_audit_batch_117_119.py`, celý tok v dočasném prostředí,
nic živého). Živý běh níže proběhne až po pushi dávky 117–118,
restartu služeb na notebooku a výslovném schválení majitele; do té
doby je bod 119 ve `vyvoj.md` označený `[~]`.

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
| 1 | Health | `etsybrowser_health` | `ok=true`, aktuální commit, 162 viditelných nástrojů pro write scope, brány vynucené, DB integrita OK |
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
| 1 | Health | | | |
| 2 | Import výzkumu | | | |
| 3 | Výroba bundle | | | |
| 4 | Přenos souboru | | | |
| 5 | Mockupy | | | |
| 6 | Delivery URL | | | |
| 7 | Licenční evidence | | | |
| 8 | Žádost o schválení | | | |
| 9 | Draft dry-run | | | |
| 10 | Draft živě | | | |
| 11 | Sync | | | |
| 12 | Analytika a report | | | |
| 13 | Záloha | | | |
| 14 | Vzdálená aktualizace | | | |

## Kritéria splnění

- Všechny kroky 1–13 proběhly jen přes MCP nástroje; GUI použité
  jen pro rozhodnutí schválení majitelem.
- Tabulka pokrytí `docs/mcp-pokryti-gui.md` bez prázdných řádků:
  každá funkce má nástroj, nebo zdokumentovanou výjimku majitele.
- Nic nebylo publikováno, aktivováno ani smazáno bez schválení
  a úplné licenční evidence.
