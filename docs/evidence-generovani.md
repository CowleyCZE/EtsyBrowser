# Evidence přímého generování, kandidáti a licenční brána

Body 125–127 navazují na registr modelů a Cloudflare klienta bodu 124.
Samotné vygenerování obrázku nestačí: publikovatelný draft přímého
generování musí mít úplný původ, výběr majitele, licenční evidenci
kryjící hashe finálních souborů a AI disclosure v popisu.

## Tři vrstvy evidence

1. **SQLite migrace v11–v12**
   - `generation_batches` (v12, bod 126): produkt, název/téma,
     původní a přesně odeslaný prompt, negativní prompt, požadovaný
     počet kandidátů (výchozí 8, nejvýš 24), retence nevybraných
     souborů (výchozí 14 dní), stav
     collecting/awaiting_selection/selected/closed a časy výběru
     a uzavření.
   - `generation_runs`: produkt, poskytovatel, přesný model, verze
     registru, licence a URL model card/podmínek/data usage, datum
     ověření podmínek, původní prompt, přesně odeslaný prompt,
     negativní prompt, seed, guidance, kroky, rozměry, odhad a
     případná skutečná spotřeba neuronů, stav a čas generování.
   - `generation_candidates`: běh, produkt, dávka a pozice v dávce,
     cesta souboru, SHA-256, formát/rozměry/velikost, stav
     pending/selected/rejected/deleted, kontroly
     značek/postav/textu/podobnosti včetně kdo a kdy je zapsal,
     poznámka výběru nebo důvod zamítnutí, požadované úpravy, kdo
     a kdy rozhodl, kompozice a čas/důvod retenčního smazání.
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
   dávky, všechny běhy a kandidáti včetně zamítnutých a retenčně
   smazaných, kontroly, výběr/zamítnutí a úpravy, finální
   a marketingové soubory s hashi a licenční záznamy. Export je
   atomický a před zápisem synchronizuje automatické licenční
   záznamy.

3. **`licenses_assets`**
   Vybraný kandidát automaticky vytvoří/aktualizuje záznam
   `generated_image` s licencí modelu, proof cestou na
   provenance.json a krytými cestami i SHA-256 kandidáta a všech
   aktuálních finálních souborů. Font, upscaler a mockup se dokládají
   samostatně jako `font`, `upscaler` a `mockup`; hashe se spočítají
   z existujících krytých souborů, pokud je volající nedodá.

## Dávky, kontaktní list a lidský výběr (bod 126)

Dávka se založí v GUI `/manager/candidates` nebo MCP nástrojem
`manager_generation_batch_create`. Založení nic negeneruje.
Kandidáti se po generování zapisují jednotlivě s `batch_id` a
pozicí, nebo najednou přes `manager_generation_batch_record`;
prompt kandidáta musí sedět s přesně odeslaným promptem dávky.
Chyba jedné položky dávkového zápisu se vrátí zvlášť a nezahodí
ostatní kandidáty, za které už mohla být spotřebovaná kvóta.

GUI i MCP umí seznam/detail dávek a kandidátů, miniatury a JPEG
kontaktní list. Kontaktní list se ukládá do
`03_Metadata/contact-sheets/` produktu, ukazuje pozici/ID, stav,
seed a souhrn kontrol; chybějící, smazaný nebo hashově změněný
soubor se vykreslí jako placeholder, ne jako platný kandidát.

Kontroly značek/postav/textu/podobnosti může po vizuální kontrole
zapsat Muse. Samotný výběr nebo zamítnutí ale vždy vyžaduje
výslovné rozhodnutí majitele, důvod/poznámku a volitelné
požadované lokální úpravy; v MCP se to potvrzuje
`owner_confirmed=true` až po tomto rozhodnutí.

### Retence nevybraných souborů

Výchozí retence je 14 dní a nastavuje se pro dávku (0–365 dní):

- vybraný kandidát se retenčně nikdy nemaže;
- zamítnutý kandidát je způsobilý po uplynutí retence od
  rozhodnutí majitele;
- čekající kandidát je způsobilý až poté, co majitel v dávce
  (nebo u kandidáta bez dávky u produktu) někoho vybral, a po
  uplynutí retence od výběru/vzniku kandidáta;
- před výběrem majitele se čekající soubory nemažou, aby o ně
  majitel nepřišel dřív, než je uvidí.

Úklid má vždy náhled. Mažou se jen soubory v povolených kořenech,
jejichž aktuální SHA-256 sedí s evidencí. Chybějící soubor se
označí jako smazaný bez mazání čehokoli jiného; změněný hash nebo
cesta mimo povolené kořeny úklid daného kandidáta blokují.
Metadata, prompt, seed, kontroly, rozhodnutí a SHA-256 zůstávají
v DB i provenance.json. GUI úklid vyžaduje potvrzení
zaškrtávátkem, MCP úklid výslovné potvrzení majitele a dvoufázový
confirm_token z dry-runu.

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
- kompozice s textem vyžaduje evidenci fontu kryjící hashe
  finálních souborů, použitý upscaler evidenci upscaleru kryjící
  hashe finálních souborů a marketingové soubory/mockupy evidenci
  mockupu kryjící hashe marketingových souborů (bod 127);
- provenance.json existuje, patří produktu a kryje vybrané
  kandidáty i aktuální hashe finálních a marketingových souborů;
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
- `manager_generation_batch_create` (W): založení dávky kandidátů.
- `manager_generation_batch_record` (W): zápis dávky už
  vygenerovaných kandidátů s výsledkem po položkách.
- `manager_generation_batches_list`, `manager_generation_batch_detail`,
  `manager_generation_candidates_list`,
  `manager_generation_candidate_detail` a
  `manager_generation_candidate_thumbnail` (R): dávky, kandidáti
  a miniatury pro kontaktní list.
- `manager_generation_candidate_checks_set` (W): kontroly motivu.
- `manager_generation_contact_sheet_create` (W): JPEG kontaktní
  list dávky/produktu/vybraných kandidátů.
- `manager_generation_retention_preview` (R): náhled retence.
- `manager_generation_retention_cleanup` (W): dvoufázový retenční
  úklid po výslovném potvrzení majitele.

- `manager_generation_fonts_list` (R) a
  `manager_generation_font_register` (W): registr licencovaných
  fontů pro lokální sazbu (bod 127).
- `manager_generation_upscaler_diagnostics` (R): ověření
  Real-ESRGAN binárky/modelů/hashů a Lanczos fallbacku.
- `manager_generation_compose_candidate` (W): master, tiskové
  velikosti, ZIP, náhledy/mockupy a licenční evidence.
- `manager_generation_mockups_create` (W): mockupy z masteru,
  vlastní scény nebo evidované šablony.

Detail lokální kompozice: `docs/lokalni-kompozice-tisk.md`.
Kvótový ledger/nastavení následuje v bodu 128.
