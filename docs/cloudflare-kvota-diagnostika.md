# Cloudflare kvóta, nastavení a diagnostika (bod 128)

Bod 128 uzavírá přímé generování z bodů 124–127 o denní kvótový
ledger, maskované nastavení, lokální diagnostiku a hlídané živé
generování kandidátů. Cíl je jednoduchý: **generování nad interní
strop se vůbec nespustí a tajemství se nikde nezobrazují**.

## Nastavení majitele

Account ID a API token se zadávají jen v lokálním GUI
**Nastavení → Klíče**:

- `CLOUDFLARE_ACCOUNT_ID` — Account ID z Cloudflare dashboardu,
- `CLOUDFLARE_API_TOKEN` — token s oprávněními
  `Workers AI - Read` a `Workers AI - Edit`.

Obě pole jsou tajná. GUI ukazuje jen „nastaveno/nenastaveno“,
prázdné pole při uložení znamená beze změny a hodnoty se ukládají
do lokálního `.env` s právy 600. Přes MCP je nelze číst ani
zapisovat; `settings_get` vrací jen maskovaný stav a
`settings_update` tajná pole odmítne. Token ani Account ID nikdy
nepatří do chatu, GitHubu, logů, metadat kandidátů ani ledgeru.

Netajné volby jsou v GUI Nastavení i v `config.json` sekci
`cloudflare` a přes MCP whitelist `settings_update`:

| Volba | Výchozí | Rozsah |
|---|---:|---:|
| `daily_internal_cap_neurons` | 8 000 | 0–10 000 |
| `timeout_seconds` | 180 | 10–600 |
| `max_attempts` | 3 | 1–5 |

Účet zůstává na Workers Free. Workers Paid se neaktivuje.

## Odhad a interní strop

Workers Free má 10 000 neuronů denně s resetem o půlnoci UTC.
EtsyBrowser používá přísnější interní strop **8 000 neuronů za
UTC den**, aby zůstala rezerva na rozdíl mezi odhadem a skutečným
účtováním Cloudflare.

Odhad pro povolený model
`@cf/black-forest-labs/flux-2-klein-4b` počítá 26,05 neuronu za
výstupní dlaždici 512×512 podle poměrné plochy:

- 1× 1280×1920 ≈ 244,22 neuronu,
- 8× 1280×1920 ≈ 1 953,76 neuronu,
- pilot 18× 1280×1920 ≈ 4 395,96 neuronu.

`generation_estimate` nově vrací i sekci `cloudflare` s odhadem.
Přesnější denní pohled dává
`manager_generation_quota_estimate`: odhad, dnešní použitou část,
zbývající rozpočet, zbytek po generování a čas resetu.

## Ledger (migrace v13)

Tabulka `generation_quota_ledger` eviduje každou rezervaci:

- UTC den kvóty, model, dávku/produkt, počet a rozměr,
- odhad, případnou skutečnou hodnotu a konzervativně započítané
  neurony,
- stav `reserved`, `committed`, `partial`, `released`, `expired`,
  `failed` nebo `failed_unknown`,
- idempotency key, časy rezervace/zahájení/dokončení a sanitizovanou
  chybu bez tajemství.

`generation_runs.quota_ledger_id` váže úspěšné běhy na ledger, aby
se spotřeba nepočítala dvakrát. Starší běhy zapsané mimo ledger se
do denního součtu přičítají zvlášť.

Rezervace vzniká atomicky (`BEGIN IMMEDIATE`) před vytvořením
Cloudflare klienta a před prvním síťovým voláním. Souběžné GUI/MCP
joby proto nemohou společně překročit strop. Rezervace bez
zahájeného generování po 60 minutách expiruje bez spotřeby;
rezervace expirovaná po zahájení se konzervativně účtuje jako
`failed_unknown`.

## Chyby a účtování

- Úspěšný kandidát: účtuje se odhad, soubor se atomicky uloží do
  `00_Candidates/batch-<id>/` a hned zapíše do evidence bodů
  125–126.
- Autentizace, validace, vyčerpaná kvóta Cloudflare nebo chyba
  připojení před odesláním: neúčtuje se.
- Read timeout/reset/nejednoznačná chyba po odeslání: účtuje se
  odhad jako nejistá spotřeba, protože generování mohlo proběhnout.
- Částečný úspěch: úspěšní kandidáti zůstanou evidovaní, ledger
  skončí jako `partial` a další kandidáti se po chybě nespouštějí.
- Opakování se stejným idempotency key po dokončení vrátí existující
  výsledek a negeneruje znovu.

## GUI a MCP

GUI `/manager/candidates` ukazuje kartu Cloudflare kvóty a
diagnostiky: připravenost, nastaveno/nenastaveno, dnešní ledger,
zbývající rozpočet, reset a formulář odhadu počtu/rozměru.
Diagnostika je čistě lokální — nevolá síť a negeneruje.

Nové MCP nástroje:

- `manager_generation_cloudflare_diagnostics` (R) — lokální
  diagnostika bez tajemství, sítě i generování,
- `manager_generation_quota_status` (R) — dnešní ledger, historie
  a zbývající rozpočet,
- `manager_generation_quota_estimate` (R) — odhad a zda se vejde
  do stropu,
- `manager_generation_cloudflare_generate` (X, dvoufázově) —
  hlídané živé generování kandidátů dávky jako job.

Živé generování má `dry_run=true` jako výchozí. Dry-run vrátí
odhad, ledger a blokery a vydá `confirm_token`. Živý běh navíc
vyžaduje `owner_confirmed=true` až po výslovném souhlasu majitele
s konkrétním odhadem a neprázdný `idempotency_key`. Job před sítí
rezervuje celý odhad; nad strop skončí chybou bez vytvoření klienta.

Po bodu 128 bylo celkem 199 MCP nástrojů (R91/W82/X19/D7); write klíč viděl 192. Body 132–134 přidaly pět nástrojů, po noční dávce je celkem 204 (R94/W83/X20/D7) a write klíč má po nasazení vidět 197.

## Testy

`tests/test_cloudflare_quota.py` běží offline s fake klientem.
Pokrývá odhad, zakázaný model, strop nad Workers Free, diagnostiku
bez tajemství, atomickou rezervaci a odmítnutí nad strop,
idempotenci, expiraci, neledgerované běhy, zápis kandidátů a vazbu
na ledger, částečnou chybu, nejistou spotřebu, maskované GUI/MCP
nastavení a MCP dry-run. Živé Cloudflare generování v CI není.
