# Retrospektiva auditu funkcí 22. 12. 2026 (bod 85)

Etapa: audit všech funkcí (body 91–119), propojení Muse přes MCP
(scopes R/W/X/D, 169 nástrojů), přenos souborů, vzdálená
aktualizace a částečný živý akceptační běh vč. draftu Melnik.

## Co fungovalo

- **Dávky s jedním commitem a schválením majitele** před pushem;
  každá dávka měla testy a poctivé poznámky, co není živě ověřené.
- **Fail-closed brány**: draft dry-run před schválením hlásil jediný
  bloker (schválení majitele), po schválení v GUI prošel živě za
  23 s vč. 8 obrázků a digitálních souborů, bez timeoutu.
- **Vzdálená aktualizace** proběhla živě třikrát (vč. odmítnutí při
  dirty tree kvůli runtime datům — brána zachytila skutečný stav).
- **Akceptace odhalila mezeru**: žádost o schválení potřebovala
  interní ID, které žádný nástroj nevracel; oprava (overview vrací
  product_id/idea_id/listing_id) byla malá a okamžitá.
- **CI** (secret-scan, matice 3.11/3.12, pip-audit) celé zelené po
  opravě závislostí (pillow 13, fastmcp 3) a časově závislého testu.

## Co změnit / poučení

- **Runtime data do gitu nepatří**: jobs_history, sync_report,
  listing_registry, zámky tokenů a importy blokovaly vzdálenou
  aktualizaci, dokud nedostaly .gitignore a `git rm --cached`.
  Nové runtime soubory přidávat do .gitignore rovnou s funkcí.
- **Health nesmí věřit pouhé odpovědi portu**: na 8080 běží
  SearXNG a GUI na fallbacku 8081, TCP kontrola hlásila falešné
  reachable. Opraveno ověřením identity a runtime souborem portu.
- **Časově závislé testy** (monitoring cloud exportu) padají jen
  po poledni; mtime v testech nastavovat explicitně.
- **Licence jsou úzké hrdlo publikace**: 0/5 produktů ověřeno,
  drafty vznikají, ale publikovat nelze. Doklady řešit před
  výrobou dalších produktů, ne po ní.
- **Neověřené vazby a remote-only listingy** se hromadí; sync je
  hlásí, ale úklid potřebuje rozhodnutí majitele (D nástroje).

## Nové body

Přidané do `vyvoj.md` (sekce S): 120 převzetí Two Storks at Sunset
do skladu, 121 odstranění neověřených vazeb Botanical/Hydrangea
přes D nástroj po schválení, 122 dokončení akceptace 119
(kroky 2, 3, 5, 6, 7), 123 import návštěvnosti pro analytiku.
