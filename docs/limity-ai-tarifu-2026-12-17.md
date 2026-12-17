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

## Pollinations (obrázky/mockupy, model flux)

Aplikace volá `https://gen.pollinations.ai/image/{prompt}?model=flux…`
(`automation/super_robot.py`) a používá `POLLINATIONS_API_KEY`.

| Limit (anonymně / bez klíče) | Hodnota |
|---|---|
| Text (Classic API) | 100 odpovědí/IP/den, reset o půlnoci UTC (od 26. 11. 2026), nad limit HTTP 402 |
| Rychlost obrázků | cca 1 obrázek / 15 s (flux, Z-Image, Klein) |
| Prompt | max 16 000 znaků (free text) |
| Obrázky flux | bez pevného denního limitu, ale s tempem 1/15 s ≈ 5 760/den teoreticky |

Zdroje: agentdeals.dev/vendor/pollinations-ai, freellmapihub.com/p/pollinations,
aicredits.dev/submissions/113-pollinations-ai-free-api-no-signup-required.

Pozn. k tarifu „Seed" (registrace zdarma): 0,15 Pollen/hod, vyšší limity
a bez vodoznaku; Pollen 1 USD/1. Aplikace má klíč — po revokaci uniklého
klíče (P0) si založit nový účet; bez klíče funguje anonymní režim s limity
výše.

## Náhradní postup při vyčerpání (bod 82, runbook)

1. **Groq 429/limit:** přepnout `groq.model` v `config.json` na jiný free model
   (např. `gpt-oss-20b` — nižší tokenové limity se ale liší, ověřit v konsoli),
   nebo počkat do resetu (den/UTC), nebo práci rozložit na další dny.
2. **Pollinations 402/429:** dodržet tempo ≥ 15 s/obrázek (aplikace generuje
   mockupy dávkově — mezi obrázky čekat), případně použít lokální fallback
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
