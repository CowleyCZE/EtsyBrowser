# Lokální nasazení a provozní monitoring (body 75 a 77)

Řídicí vrstva běží lokálně vedle stávajícího GUI, žádný další server
ani účet není potřeba.

## Start

```bash
python -m gui        # GUI včetně řídicí vrstvy, výchozí port 8080
```

Stránky řídicí vrstvy: `/manager` (přehled), `/manager/opportunities`,
`/manager/analytics`, `/manager/monitoring`. Databáze vznikne při prvním
importu v `data/manager.db`; migrace běží automaticky se zálohou před
změnou schématu (bod 28).

## Monitoring

- `/manager/monitoring` — offline kontroly bez síťových volání:
  databáze (existence, integrita, verze schématu), selhané/běžící úlohy,
  čekající schválení, stáří poslední zálohy, volné místo na disku,
  přítomnost klíčů a Etsy tokenu (jen ano/ne, hodnoty se nezobrazují).
  Kritické stavy jsou označené ✗, varování !.
- `/diagnostics` — živé ověření klíčů, tokenu, upscaleru a disku
  (síťové pingy); používat před generováním a publikací.

Doporučený rytmus: monitoring při každém startu GUI a v týdenním
provozním rytmu (bod 78); diagnostiku před publikací.

Ověřeno offline testy `tests/test_manager_operations.py`: GUI startuje,
stránky `/`, `/manager` a `/manager/monitoring` vrací 200, monitoring
pozná chybějící zálohu, selhanou úlohu i starou zálohu.
