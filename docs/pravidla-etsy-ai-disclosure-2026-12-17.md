# Pravidla Etsy a AI disclosure (bod 81 vyvoj.md)

Zjištěno: 17. prosince 2026, zdroj: Etsy Seller Handbook a Help Center (odkazy níže),
doplňky ze souhrnů z 2026. Slouží jako kontrolní seznam před každou publikací;
před publikací vždy aktuální znění ověřit přímo v Seller Handbook (pravidla se mění).

## 1. AI obsah na Etsy — co je a není povolené

Zdroj: etsy.com/seller-handbook/article/1275449912004 („What is Etsy's stance on AI creations?")

- **AI-generované digitální umění je povolené**, pokud:
  - je **uvědoměle zveřejněno v popisu listingu**, že vzniklo s pomocí AI
    (stačí jedna jasná věta, např. „This artwork was created with an AI tool
    from my original prompt"),
  - **prodávající má vlastní tvůrčí podíl** — vlastní prompty a vedení procesu;
    kupování cizích promptů nebo generování bez vlastního vkladu není povolené.
- **Zakázané i se zveřejněním**: čistě botem generované listiny, prodej balíčků
  promptů, AI-generované funkční návody (střihy, recepty, how-to).
- **Digital downloads** musí být *made and/or designed by you* — přesouvání
  nebo přeprodej cizího AI obsahu není povolené ani se zveřejněním.

## 2. Požadavky na digitální listingy

Zdroj: help.etsy.com/hc/en-us/articles/115015628347

| Požadavek | Hodnota |
|---|---|
| Počet souborů na listing | max **5** |
| Velikost souboru | max **20 MB** na soubor |
| Varianty | digitální listingy **nemají varianty** (barva/velikost) |
| Doručení | instant download, nebo made-to-order |
| Náhledy | musí ukazovat skutečný obsah souborů |

**Dopad na aplikaci**: nahrávání po ~20 MB částech (Part1/2/3.zip) odpovídá
limitu 20 MB/soubor — dodržovat. Max 5 souborů/listing znamená, že velké
bundly (30 tiskových souborů) se musejí balit do ≤ 5 ZIPů po ≤ 20 MB; aktuální
produkty toto splňují (3 části). Variace nepoužívat — aplikace je u digitálních
listingů stejně nenastavuje.

## 3. Kontrolní seznam před publikací (zkontrolovat u každého listingu)

1. Popis obsahuje větu o použití AI (anglicky, odpovídá skutečnosti).
2. Prompty a tvůrčí podíl jsou vlastní — doložitelné (prompt uvedený
   v `data/prompts.json` / produktové metadatech).
3. K produktu existuje úplný licenční záznam v `licenses_assets` (fonty,
   assety, mockup šablony) — viz docs/licencni-audit-2026-12-14.md; bez něj
   publikace zablokovaná (brána v aplikaci).
4. Motiv neobsahuje cizí dílo, značku, postavu ani fotku bez práv.
5. Soubory: ≤ 5, každý ≤ 20 MB, obsah odpovídá náhledům.
6. Kategorie „Digital", bez variant, správná cena a měna dle kalkulace.
7. Náhledy = skutečný obsah (render z reálných print souborů, ne ilustrační).

## 4. Pravidelná kontrola (bod 81)

- Frekvence: před každou publikací projít sekci 3; jednou za měsíc zkontrolovat
  změny v Seller Handbook (sekce „Creativity Standards" a „AI").
- Při každé změně pravidel: aktualizovat tento dokument s datem a zapísat
  nový bod do vyvoj.md, pokud změna vyžaduje úpravu aplikace.
- Zdroje k přímé kontrole:
  - https://www.etsy.com/seller-handbook/article/1275449912004 (AI stance)
  - https://help.etsy.com/hc/en-us/articles/115015628347 (digitální listingy)
  - Seller Handbook → Creativity Standards (zakázaný obsah, reselling)
