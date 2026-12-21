# Limity free tarifů AI služeb (body 4 a 82 vyvoj.md)

Zjištěno: 17. prosince 2026, zdroj: veřejné webové zdroje (uvedeny u každé položky).
Neověřeno živým voláním API — limity slouží jako orientační plánovací čísla; přesné
aktuální limity vrací chyby 429/402 přímo od služby.

## Groq (texty: SEO, popisy, titulky)

Aplikace používá model `openai/gpt-oss-120b` (konfigurovatelné v `config.json`,
sekce `groq` — `automation/super_robot.py`).

| Limit free tarifu | Hodnota (od 14. 12. 2026) |
|---|---|
| Požadavky | **10/min** a **100/den** na organizaci |
| Tokeny | 8 000/min; 200 000/den (modely gpt-oss-120b, gpt-oss-20b, Qwen3 27B) |

Zdroje: klymentiev.com/blog/groq-pricing, klymentiev.com/blog/groq-api-free-tier
(označují změnu účinnou od 14. 12. 2026, oznámenou e-mailem).

Dopad na provoz: 100 požadavků/den pokryje generování textů pro pár produktů
deně (1 produkt ≈ 3–5 volání: title, description, tags, případné opakování).
Dávkové generování více produktů za den může limit narazit — plánovat po 2–3
producitech denně nebo přejít na placený tarif.

## Pollinations (obrázky/mockupy, FLUX.1 schnell)

Aktualizace 21. 12. 2026 (bod 89): ověřeno v živém katalogu
`gen.pollinations.ai/image/models`. Aplikace volá
`https://gen.pollinations.ai/image/{prompt}?model=black-forest-labs/flux.1-schnell…`
(`automation/super_robot.py`, přepsatelné `POLLINATIONS_MODEL`) a používá
`POLLINATIONS_API_KEY` (sk_ klíč). Katalogové „neomezeně bez registrace“ už
neplatí: bez klíče a kladného Quest/placeného zůstatku Pollen generování
neproběhne (HTTP 402).

| Položka (katalog 21. 12. 2026) | Hodnota |
|---|---|
| Kanonický model (dřívější alias `flux`) | `black-forest-labs/flux.1-schnell` |
| Cena | 0,002 Pollen/obraz (1 Pollen ≈ 1 USD), `paid_only=false` — lze platit Quest Pollen |
| Zero-price obrazový model | v katalogu žádný (`image/models?free=true` prázdné) |
| Licence modelu | FLUX.1 [schnell] Apache 2.0 (komerční použití modelu povoleno); podmínky Pollinations: „Model licences vary; verify before commercial use“ |
| Anonymní Classic | jen náhledová záloha (malé rozlišení), ne pro prodejní soubory |

Quest Pollen je jednorázový, ne trvalý free tarif: po vyčerpání přijde 402
a aplikace tvrdě zastaví (nikdy sama nedobíjí, rozpočet 0 €). U 429 se
respektuje hlavička `Retry-After`. Zůstatek ukazuje Diagnostika v GUI
(`/account/balance`, má-li k němu klíč oprávnění), jinak
enter.pollinations.ai. Ke každému vygenerovanému obrázku vzniká doklad
původu `.pollinations.json` (model, seed, prompt, datum, podmínky) pro
licenční evidenci; publikace dál jen po schválení a doložení licencí.

Starší orientační limity (17. 12. 2026, veřejné zdroje): text Classic
100 odpovědí/IP/den anonymně, rychlost obrázků cca 1/15 s. Zdroje:
gen.pollinations.ai/image/models (živý katalog, 21. 12. 2026),
huggingface.co/black-forest-labs/FLUX.1-schnell (licence apache-2.0).

## Náhradní postup při vyčerpání (bod 82, runbook)

1. **Groq 429/limit:** přepnout `groq.model` v `config.json` na jiný free model
   (např. `gpt-oss-20b` — nižší tokenové limity se ale liší, ověřit v konsoli),
   nebo počkat do resetu (den/UTC), nebo práci rozložit na další dny.
2. **Pollinations 402/429:** 402 = nedostatek Pollen, aplikace zastaví a
   nedobíjí — uplatnit Quest odměny, nebo počkat a použít lokální fallback.
   429 se řeší podle `Retry-After`. Lokální fallback:
   `render_mockup` bez AI (skládání z PNG šablon, které je jádro mockupů
   stejně) — obrázky produktů nemusí vznikat generováním vůbec.
3. **Obojí:** generování je vždy úloha s `job_id` a logem — při limitu úloha
   selže čitelně, obnova je opakovaný běh bez ztráty dat.

## Pravidelná kontrola (bod 82)

- Frekvence: jednou za měsíc, nebo po jakékoli chybě 429/402.
- Postup: zkontrolovat oficiální dokumenty tarifu (Groq console → limits,
  Pollinations docs), porovnat s touto tabulkou, aktualizovat datum a zdroj.
- Minulá změna: Groq zpřísnil limity 14. 12. 2026, Pollinations zavedl
  100/den pro anonymní text 26. 11. 2026 — limity se mění i mezi většinovými
  kontrolami, spoléhat na chybové kódy za běhu.
