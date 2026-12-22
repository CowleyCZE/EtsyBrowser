# Přímé generování přes Cloudflare Workers AI

Bod 124 přidává registr povolených modelů a klienta Cloudflare
Workers AI. Je to základ přímého generování s čistou licencí;
evidence generování, kandidáti a výběr majitele, lokální kompozice
a kvótový ledger následují v bodech 125–128. Samotný bod 124
ještě nepřidává tlačítko do GUI ani MCP nástroj a nic živě
negeneruje.

## Povolený model

Jediný povolený model pro komerční výrobu je přesné ID:

```text
@cf/black-forest-labs/flux-2-klein-4b
```

- FLUX.2 [klein] 4B je podle model card Black Forest Labs plně
  otevřený pod Apache License 2.0 a váhy lze používat komerčně.
- Cloudflare model hostuje ve Workers AI, kroky jsou pevně 4 a
  vstupy se posílají jako multipart form data i pro samotný prompt.
- Registr je verzovaný v `automation/model_registry.py` a obsahuje
  licenci, URL model card, URL podmínek Cloudflare, URL data-usage
  stránky a datum ověření 22. 12. 2026.
- Alias `flux`, samotné `flux-2-klein-4b`, FLUX.2 [dev],
  FLUX.2 [klein] 9B i jakýkoli neuvedený model klient odmítne
  ještě před síťovým voláním. Klein 9B je nekomerční.
- Apache 2.0 řeší právo používat model, ale nezaručuje, že
  konkrétní výstup neporušuje práva třetí osoby. Kontrola motivu,
  značek, postav a textu a lidský výběr zůstávají povinné.

Zdroje ověřené 22. 12. 2026:

- Model: https://developers.cloudflare.com/workers-ai/models/flux-2-klein-4b/
- Parametry a multipart:
  https://developers.cloudflare.com/changelog/post/2026-01-15-flux-2-klein-4b-workers-ai/
- Ceny: https://developers.cloudflare.com/workers-ai/platform/pricing/
- Data usage:
  https://developers.cloudflare.com/workers-ai/platform/data-usage/
- Podmínky:
  https://www.cloudflare.com/service-specific-terms-developer-platform/
- Model card:
  https://huggingface.co/black-forest-labs/FLUX.2-klein-4B/blob/main/README.md
- Licence: https://www.apache.org/licenses/LICENSE-2.0

## Klient

`automation/cloudflare_ai.py` poskytuje
`CloudflareWorkersAIClient`. Vlastnosti:

- Account ID a token čte `from_env()` jen z
  `CLOUDFLARE_ACCOUNT_ID` a `CLOUDFLARE_API_TOKEN` v lokálním
  prostředí. Hodnoty se nezapisují do metadat ani logů.
- Prompt se posílá přesně tak, jak ho zadá volající kód; klient
  tiše nepřidává `8k, centered, masterpiece` ani jiný suffix.
- Výchozí rozměr je 1280×1920 px pro poster 2:3. Povolené meze
  modelu jsou 256–1920 px na stranu.
- Seed lze zadat pro reprodukovatelnost; bez seedu se vygeneruje
  náhodný a zapíše do metadat. Guidance je volitelná.
- Referenční obrázky klient zatím nepřijímá. Jejich původ a
  licence musí nejdřív pokrýt evidence v bodu 125.
- Odpověď se čte streamovaně s limitem 40 MiB, base64 obrázek
  z `result.image` se dekóduje a ověří přes Pillow. Přijme se
  PNG, JPEG nebo WebP; přímá obrazová odpověď je defenzivní
  fallback.
- Metadata výsledku obsahují poskytovatele, přesný model, licenci
  a URL podmínek, verzi registru, přesný prompt, seed, guidance,
  pevné kroky, požadované i skutečné rozměry, formát, velikost,
  SHA-256 obrázku, odhad neuronů, počet pokusů a čas v UTC.
  Neobsahují Account ID ani token.

## Retry a kvóta

Generování není idempotentní, takže klient opakuje jen bezpečné
chyby:

- HTTP 429 bez známky vyčerpané denní kvóty, HTTP 500/502/503/504;
- connect timeout, kdy se spojení vůbec nenavázalo;
- `Retry-After` se respektuje, nejdéle 180 sekund;
- nejvýše 3 pokusy ve výchozím nastavení.

Neopakuje se:

- chyba nastavení, validace, autentizace ani zakázaný model;
- vyčerpaná denní kvóta neuronů;
- read timeout nebo reset po odeslání, protože generování už
  mohlo proběhnout a kvóta se mohla započítat;
- vadný base64 nebo neplatný obrázek.

Chybové hlášky poskytovatele se zkracují a sanitizují. Pokud by
Cloudflare v chybě vrátil token nebo Account ID, klient je
nahradí značkou `[redacted]`.

## Odhad neuronů

Cloudflare k 22. 12. 2026 uvádí pro tento model 26,05 neuronu za
výstupní dlaždici 512×512 a 5,37 neuronu za vstupní dlaždici.
Workers Free má 10 000 neuronů denně; po vyčerpání požadavky na
Free plánu selžou. Interní strop 8 000 neuronů denně, atomickou
rezervaci a denní ledger přidává bod 128; detail je v
`docs/cloudflare-kvota-diagnostika.md`.

Orientační odhady podle poměrné plochy:

| Rozměr | Odhad |
|---|---:|
| 1024×1024 | 104,20 neuronu |
| 1024×1536 | 156,30 neuronu |
| 1280×1920 | 244,22 neuronu |
| 8× 1280×1920 | 1 953,76 neuronu |

Skutečné účtování může Cloudflare zaokrouhlit jinak; odhad není
doklad o spotřebě.

## Manuální nastavení tokenu

Token vytvoří majitel až před prvním živým testem. Nikdy se
neposílá do chatu ani do GitHubu.

1. Otevřít Cloudflare dashboard a přihlásit se nebo vytvořit účet.
2. V levém menu otevřít **AI → Workers AI**.
3. Kliknout **Use REST API**.
4. Kliknout **Create a Workers AI API Token**.
5. Zkontrolovat oprávnění `Workers AI - Read` a
   `Workers AI - Edit`, kliknout **Create API Token** a token
   zkopírovat.
6. Na stejné stránce zkopírovat **Account ID**.
7. Hodnoty vložit v lokálním GUI **Nastavení → Klíče** do polí
   Cloudflare Account ID a Cloudflare API token. Uloží se jen do
   lokálního `.env` a v GUI se nikdy nezobrazují.
8. Nechat účet na Workers Free; neaktivovat Workers Paid.

## Testy

`tests/test_cloudflare_ai.py` běží celé offline s fake HTTP
session. Pokrývá allowlist a zakázané varianty, odhad neuronů,
validaci parametrů, multipart tvar požadavku, metadata bez
tajemství, sanitizaci chyb, kvótu, retry pravidla a limity
odpovědi. Kvótový ledger a hlídané generování pokrývá
`tests/test_cloudflare_quota.py`. Živý test v CI není.
