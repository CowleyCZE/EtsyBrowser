# Evidence přímého generování a licenční brána

Bod 125 navazuje na registr modelů a Cloudflare klienta bodu 124.
Samotné vygenerování obrázku nestačí: publikovatelný draft přímého
generování musí mít úplný původ, výběr majitele, licenční evidenci
kryjící hashe finálních souborů a AI disclosure v popisu.

## Tři vrstvy evidence

1. **SQLite migrace v11**
   - `generation_runs`: produkt, poskytovatel, přesný model, verze
     registru, licence a URL model card/podmínek/data usage, datum
     ověření podmínek, původní prompt, přesně odeslaný prompt,
     negativní prompt, seed, guidance, kroky, rozměry, odhad a
     případná skutečná spotřeba neuronů, stav a čas generování.
   - `generation_candidates`: běh, produkt, cesta souboru, SHA-256,
     formát/rozměry/velikost, stav pending/selected/rejected/deleted,
     kontroly značek/postav/textu/podobnosti, poznámka výběru nebo
     zamítnutí, úpravy, kdo a kdy vybral a kompozice.
   - `products.evidence_profile`: `legacy` nebo
     `direct_generation`. Navázání běhu/kandidáta profil nastaví na
     přímé generování.
   - `product_files.sha256`: hash finálních, marketingových a master
     souborů z importu skladu.
   - `licenses_assets`: druh assetu, kryté cesty, kryté SHA-256,
     URL a datum ověření licence, idempotentní `evidence_key` a
     vazba na běh/kandidáta.

2. **`03_Metadata/provenance.json`**
   Přenositelný doklad ve složce produktu: produkt, AI disclosure,
   všechny běhy a kandidáti včetně zamítnutých, kontroly, výběr a
   úpravy, finální a marketingové soubory s hashi a licenční
   záznamy. Export je atomický a před zápisem synchronizuje
   automatické licenční záznamy.

3. **`licenses_assets`**
   Vybraný kandidát automaticky vytvoří/aktualizuje záznam
   `generated_image` s licencí modelu, proof cestou na
   provenance.json a krytými cestami i SHA-256 kandidáta a všech
   aktuálních finálních souborů. Font, upscaler a mockup se dokládají
   samostatně jako `font`, `upscaler` a `mockup`; hashe se spočítají
   z existujících krytých souborů, pokud je volající nedodá.

## Pravidla brány

Produkt přímého generování projde jako publikovatelný draft a do
publikace jen když:

- běh používá přesný model z registru bodu 124 a licence/podmínky
  v evidenci sedí s registrem;
- metadata sedí se souborem kandidáta (SHA-256, formát, rozměry);
- aspoň jeden kandidát je vybraný majitelem, s poznámkou a časem;
- kontroly `brand_check`, `character_check`, `text_check` a
  `similarity_check` jsou všechny `pass`;
- soubor vybraného kandidáta existuje a hash se nezměnil;
- finální soubory existují, mají známý aktuální SHA-256 a záznam
  `generated_image` kryje každý z nich;
- kompozice s textem vyžaduje evidenci fontu, použitý upscaler
  evidenci upscaleru a marketingové soubory/mockupy evidenci mockupu;
- provenance.json existuje, patří produktu a kryje vybrané
  kandidáty i aktuální hashe finálních souborů;
- popis listingu obsahuje přesné AI disclosure:

> This artwork was created with an AI image tool from my original
> prompt, then selected, composed and prepared for print by my shop.

Změna finálního souboru po exportu bránu znovu zavře. Po skutečné
výrobě nového finálu je potřeba znovu importovat soubory produktu
(aktualizuje SHA-256) a exportovat provenance.json; tím se
automatická licence sladí s novým obsahem.

Legacy produkty bez vazby na přímé generování bod 125 nemění:
explicitně objednaný legacy draft dál projde podle schvalovací
brány, ale publikace stále vyžaduje úplnou licenční evidenci podle
bodů 57 a 96. U legacy evidence se pokrytí hashů hlásí zvlášť,
i když zatím není podmínkou úplnosti.

## MCP nástroje

- `manager_generation_evidence_record` (W): zapíše běh/kandidáta
  z metadat Cloudflare klienta; negeneruje a nespotřebovává kvótu.
- `manager_generation_candidate_select` (W): zaznamená výběr jen
  s `owner_confirmed=true` po výslovném výběru majitele.
- `manager_generation_candidate_reject` (W): zamítnutí s důvodem,
  také jen po potvrzení majitele.
- `manager_generation_asset_evidence_add` (W): font/upscaler/mockup
  evidence včetně hashů.
- `manager_generation_provenance_export` (W): synchronizace licencí
  a export provenance.json.
- `manager_generation_evidence_verify` (R): úplnost původu a blokery.

Kandidáti, kontaktní list a GUI výběr následují v bodu 126, lokální
kompozice v bodu 127 a kvótový ledger/nastavení v bodu 128.
