# Autonomie a provoz EtsyBrowseru (body 135–142)

Stav: lokálně implementováno 25. 12. 2026, čeká na push, nasazení na
notebook a živé ověření. Aktuální cílový stav po nasazení: DB schéma
**v15**, **246 MCP nástrojů (R116/W92/X31/D7)**, write scope vidí
**239**, GUI má **96 rout** včetně `/manager/autonomy`.

„Plná autonomie“ zde neznamená neomezenou volnost. Majitel jednou
nastaví a v GUI aktivuje politiku s limity; systém uvnitř nich pracuje
a výjimky vrací jako `needs_owner`. Bez aktivní politiky je výchozí
stav bezpečně vypnutý a externí kroky se zastaví.

## Bezpečnostní hranice

- Aktivaci politiky, zvýšení limitů a uvolnění kill switche smí jen
  majitel v GUI `/manager/autonomy`. MCP pro ně nemá nástroj.
- MCP smí politiku navrhnout jako draft a kill switch zapnout.
- Rozhodnutí politiky se eviduje v `autonomy_decisions`; nikdy se
  nevytváří falešné `approvals.decided_by='owner'`.
- Licenční, readiness, souborové a publikační brány zůstávají platné.
  Politika je nemůže obejít.
- Externí akce jsou dvoufázové: `dry_run` + jednorázový
  `confirm_token`, navíc `allow` aktivní politiky.
- Mazání obrázků, souborů a sekcí politika sama nikdy nepovolí.
- Tajemství, OAuth tokeny, rclone konfigurace a soukromý klíč zálohy
  se přes MCP ani GUI autonomie nepřenášejí.
- Zálohy se nikdy nesdílejí anyone-with-link. Drive delivery má
  oddělenou cestu od záloh.

## 135 Autonomní politika a kill switch

Modul `manager/autonomy.py`, tabulky `autonomy_policies`,
`autonomy_decisions`, `autonomy_state`.

Politika je verzovaná. Návrh je vždy draft; aktivace předchozí verzi
superseduje a nastaví expiraci. Výchozí politika má `enabled=false`,
`auto_draft=false`, `auto_publish=false`, finanční strop 0 EUR,
neuronové stropy 0 a prázdné povolené akce/kategorie/témata.

Limity zahrnují:

- povolené akce, kategorie, témata a zakázané termíny;
- denní neuronový strop nejvýše 8 000 a týdenní nejvýše 56 000;
- finanční strop, cenové pásmo a maximální procentní změnu ceny;
- minimální skóre příležitosti, marže a QC;
- podmínky licence complete, ověřené delivery, AI disclosure a
  žádných blokerů;
- platnost 1–90 dní.

`evaluate()` vrací `allow`, `deny` nebo `needs_owner` s důvody,
verzí politiky a hashem sanitizovaných vstupů. Kill switch je nad
politikou; chybějící stav se čte fail-closed jako zapnutý. Zapnout ho
může MCP pro bezpečnost, uvolnit jen majitel v GUI.

MCP: `manager_autonomy_policy_get`, `manager_autonomy_policy_propose`,
`manager_autonomy_decisions_list`, `manager_autonomy_evaluate`,
`manager_autonomy_kill_switch_engage`.

## 136 Pipeline orchestrátor

Modul `manager/pipeline.py`, tabulky `pipeline_runs` a
`pipeline_steps`. Kroky:

1. research
2. idea
3. prompt
4. generation
5. qc_selection
6. composition
7. mockups
8. archive_delivery
9. listing_copy
10. license
11. draft
12. publish
13. sync
14. snapshot_analytics

Běh má checkpoint kontext, vstupní/výstupní hashe, pokusy,
exponenciální backoff, `needs_owner`, dead-letter, cancel a resume po
restartu. Dokončené kroky se neopakují. Externí kroky generation,
archive_delivery, draft a publish bez `allow` politiky handler vůbec
nespustí.

Handlery v MCP integraci používají existující evidenci/backend:
Drive delivery, Etsy sync a API snapshoty volají přímo; ostatní kroky
vyžadují checkpoint vytvořený příslušnými existujícími nástroji a bez
něj poctivě skončí `needs_owner`, místo aby duplikovaly výrobní logiku
nebo si výsledek vymyslely.

MCP: `manager_pipeline_start`, `status`, `list`, `advance`, `retry`,
`cancel`. GUI přehled je v `/manager/autonomy`.

## 137 Drive delivery

Modul `manager/drive_delivery.py`, tabulka `delivery_uploads`.
Používá existující rclone remote a scope `drive.file` přímo z
notebooku. Výchozí cesta je `Projekty/EtsyBrowser/Delivery`, oddělená
od `Projekty/EtsyBrowser/Zálohy`; cesta obsahující backup/zálohy se
odmítne.

Upload:

1. preview ověří produkt, ZIP, sklad, hash a rclone konfiguraci;
2. `rclone copyto --checksum` nahraje deterministickou cestu;
3. `rclone lsjson --hash --stat` ověří velikost a pokud možno SHA-256;
4. `rclone link` nastaví anyone-with-link jen pro čtení;
5. URL se zapíše do `03_Metadata/listing_data.json` produktu;
6. evidence uloží file ID, hash, velikost, remote cestu a stav ověření.

Rotace nahraje nový ZIP, přepne URL a až potom odvolá starý odkaz.
Revoke používá `rclone link --unlink`, nikdy nemaže soubor ani zálohy.
Živé chování `rclone link --unlink` a dostupnost SHA-256 přes
`lsjson` je nutné po nasazení ověřit na verzi rclone na notebooku.

Konfigurace: `ETSYBROWSER_DELIVERY_REMOTE`,
`ETSYBROWSER_DELIVERY_BASE_PATH`, `ETSYBROWSER_DELIVERY_RCLONE`.

MCP: `manager_delivery_preview`, `upload`, `revoke`, `list`.

## 138 Scheduler, watchdog a výjimky

Modul `manager/scheduler.py`, tabulky `scheduled_tasks`,
`scheduled_task_runs`, `watchdog_events`. Časy se ukládají v UTC a
plánují v `Europe/Prague` včetně DST.

Výchozí úlohy jsou všechny vypnuté:

- denně 07:35 API snapshot;
- denně 07:45 Etsy sync;
- denně 08:00 listing health;
- neděle 03:30 cloud záloha;
- pondělí 08:15 týdenní report;
- 1. den v měsíci 09:00 připomínka podmínek/poplatků pro majitele.

Read-only/local úlohy mohou běžet po zapnutí; external/owner-only
úlohy potřebují `allow` politiky. Retry je nejvýše 3 pokusy na výskyt
s backoffem 5 a 30 minut. Watchdog sleduje disk, zaseknuté joby,
expiraci tokenů, služby, staré schválení a stáří zálohy; notifikuje
jen nové nebo zhoršené výjimky. Bez nastaveného externího kanálu je
evidence v GUI/MCP.

Tick je `python -m manager.scheduler_tick`. Jednotky jsou v
`deploy/etsybrowser-scheduler.service` a `.timer`; instalace přes
`bash deploy/scheduler-setup.sh` timer výchozí nezapíná, zapnutí je
jen vědomě přes `--enable` majitelem/po jeho schválení.

MCP: `manager_scheduler_status`, `set_enabled`, `run_now`,
`manager_watchdog_status`, `manager_watchdog_run`.

## 139 Objednávky, recenze a účetní export

Modul `manager/orders.py`, tabulky `etsy_receipts`,
`etsy_receipt_transactions`, `etsy_reviews`, `order_issues`.

Read-only sběr přes Etsy API importuje receipts, transactions a
reviews idempotentně, sanitizuje osobní/platební údaje a promítá
objednávky do analytiky. Chybějící OAuth scope, například možný
`transactions_r`, se hlásí jako blocker; data se nevymýšlejí.

Detekce problémů zahrnuje zaplacenou neodeslanou digitální
objednávku, chybějící transakce, refund/cancel a nízkou recenzi.
Návrh odpovědi se jen eviduje, nikdy se neodesílá bez majitele.

Účetní export CSV/JSON sčítá podle měn příjmy, subtotal, daň, DPH,
dopravu a slevy. Chybějící částky jsou unknown, ne nula. Poplatky a
refundy se uvádějí jen z evidovaných dat, neodhadují se ze sazeb.

MCP: `manager_orders_collect`, `list`, `manager_reviews_list`,
`manager_order_issues_list`, `manager_accounting_export`.

## 140 Vizuální QC

Modul `manager/visual_qc.py` používá Pillow a volitelně NumPy.
Kontroluje rozměry, prázdný/černý/bílý obraz, ostrost, kontrast/jas,
artefakty/blokovost, čitelnost náhledu, perceptual hash duplicity,
podobnost s referencemi a zakázané termíny z politiky v názvu/OCR.

OCR používá lokální binárku `tesseract`, pokud existuje. Když chybí,
text i vodoznak jsou `unknown` a výsledek nemůže být `pass`; ranking
pak vyžaduje majitele. Modul si nevymýšlí právní seznam značek/postav
a z obrazu samotného značku/postavu spolehlivě nepozná.

Ranking doporučí kandidáta jen při `pass` a jasném náskoku.
`provenance_payload()` vrací JSON evidenci pro provenance.

MCP: `manager_visual_qc_diagnostics`, `analyze`, `rank`.

## 141 Experimenty a repricing

Modul `manager/experiments_autonomy.py`, tabulka
`listing_experiments`. Experiment titulu/tagů/ceny má baseline,
návrh, verzi politiky, audit aplikace, vyhodnocení po X dnech a
rollback na baseline. Bez `allow` aktivní politiky je jen návrh /
`needs_owner`.

Vyhodnocení používá přírůstky views/favorites/orders/revenue ze
snapshotů a objednávek. Chybějící nebo resetovaná data jsou unknown a
výsledek je inconclusive/needs_owner, ne vymyšlený závěr. Repricing
návrh vychází z mediánu pozorovaných cen konkurence a je oříznutý
cenovým pásmem a maximální změnou z politiky; elasticita poptávky se
neodhaduje.

MCP: `manager_experiment_propose`, `list`, `plan`, `apply`,
`evaluate`, `rollback`, `manager_repricing_proposal`.

## 142 Listing media, sekce, renew, FX a úzký scope

Modul `manager/listing_ops.py`, tabulky `fx_rates` a
`listing_media_operations`.

- Shop sections: list/create/update/assign; delete jen majitel/admin.
- Inventory/variations: čtení a úprava; změna ceny vyžaduje
  `price_change` politiku.
- Média: upload image/file, rerank, delete image/file dvoufázově;
  delete politika sama nikdy nepovolí.
- Renew: kontrola expirace a `should_auto_renew`; expired/unknown
  vždy `needs_owner`.
- FX: USD/EUR z ECB, fallback Frankfurter, cache s časem a zdrojem;
  prošlý kurz je výslovně `stale`, offline bez cache `unknown`.
- Úzký scope povoluje jen konkrétní bezpečné akce podle politiky
  místo plošného D; destruktivní akce zůstávají majitel/admin.

`EtsyClient` byl doplněn o `request_json`, delete/rerank média a
inventory get/update.

MCP: `manager_shop_sections_list`, `manager_shop_section_manage`,
`manager_listing_inventory_get`, `update`,
`manager_listing_media_operation`, `manager_listing_renew`,
`manager_fx_usd_eur`.

## GUI a dokumentace

GUI `/manager/autonomy` ukazuje politiku, audit, pipeline, delivery,
scheduler/watchdog, objednávky, QC diagnostiku, experimenty a FX.
Majitel zde navrhuje/aktivuje/vypíná politiku, ovládá kill switch a
zapíná jednotlivé scheduler úlohy.

Související dokumenty: `README.md`, `manual.md`,
`docs/mcp-pokryti-gui.md`, `docs/mcp-tool-catalog.json`,
`docs/datovy-slovnik.md`, `docs/changelog-systemu.md`, `vyvoj.md`.
