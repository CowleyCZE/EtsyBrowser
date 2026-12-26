# Lokální kompozice, tisk a mockupy (bod 127)

Bod 127 navazuje na evidenci kandidátů bodů 125–126. Z kandidáta,
kterého majitel výslovně vybral a jehož soubor stále sedí evidovanému
SHA-256, vyrobí lokálně bez Canvy:

- master PNG (výchozí nejdelší strana 5400 px; pro poměr 2:3 tedy
  3600×5400 px),
- prodejní tiskové velikosti jako JPEG sRGB, 300 DPI, kvalita 95,
- deterministický delivery ZIP s tiskovými soubory a README včetně
  AI disclosure,
- hlavní a detailní náhled ze skutečného masteru,
- vlastní syntetické mockupy (světlá a tmavá místnost) vykreslené
  kódem EtsyBrowseru, nebo mockup z externí šablony s licenční
  evidencí.

Všechny výstupy se atomicky zapisují do složky produktu, registrují
do `product_files` s SHA-256 a po výrobě se znovu exportuje
`03_Metadata/provenance.json`. Opakování se stejnými volbami a
nezměněnými výstupy je idempotentní. Staré výstupy předchozí
kompozice téhož kandidáta se odstraní jen tehdy, když byly evidované
v předchozí kompozici, leží ve složce produktu a jejich SHA-256 se
nezměnil.

## Text a registr fontů

Text se sází lokálně přes Pillow. Systémový font se nikdy nepoužije
jen proto, že existuje: nadpis/podnadpis vyžaduje font z registru
`data/font_registry.json`, nebo inline font se stejnou evidencí.

Záznam fontu obsahuje:

- `id`, `name`, cestu k TTF/OTF/TTC souboru,
- `source`, `author`, `license`, `license_url`,
- existující `proof_path` s dokladem licence,
- `allowed_use` pro komerční prodej,
- `verified_on` a SHA-256 souboru fontu.

Soubor fontu i doklad musí být v povolených kořenech (sklad, archiv,
fronta nebo `data/` projektu). Registrace ověří, že Pillow font
načte, a uloží jeho aktuální SHA-256. Kompozice podporuje pozici
textu dole/nahoře/uprostřed, barvy textu/pozadí/okraje, podíl okraje,
ohnisko ořezu a úpravy jasu/kontrastu/barvy/ostrosti.

## Upscale: ověřený Real-ESRGAN nebo Lanczos

Režimy kompozice:

- `auto`: použije Real-ESRGAN jen tehdy, když je ověřený a výstup
  projde QC bránou bodu 131; jinak Lanczos a důvod fallbacku včetně
  QC metrik neúspěšného pokusu se zapíše do kompozice i licence.
  QC kontroluje rozměry, téměř černý/bílý/prázdný obraz, extrémní
  ztrátu barevné variance, podezřelé dlaždicování a hrubou barevnou
  odchylku proti zdroji.
- `lanczos`: vždy Lanczos (Pillow), poctivě označený jako
  „ne AI upscale“.
- `realesrgan`: neověřený Real-ESRGAN i QC selhání/timeout/chybu
  odmítne, místo aby předstíral
  AI upscale.

Real-ESRGAN je ověřený jen když:

1. binárka `realesrgan-ncnn-vulkan` existuje a je spustitelná,
2. soubory modelu `<model>.param` a `<model>.bin` existují,
3. `config.json` v sekci `image` obsahuje očekávané SHA-256 obou
   souborů modelu a aktuální hashe sedí,
4. cesty jsou v povolených kořenech nebo v `tools/` projektu.

Příklad konfigurace:

```json
{
  "image": {
    "upscaler": "realesrgan",
    "upscaler_model": "realesrgan-x4plus",
    "upscaler_path": "tools/realesrgan/realesrgan-ncnn-vulkan",
    "upscaler_expected_sha256": {
      "realesrgan-x4plus.param": "<sha256>",
      "realesrgan-x4plus.bin": "<sha256>"
    },
    "upscaler_license_proof_path": "tools/realesrgan/LICENSE.txt",
    "upscaler_timeout": 900
  }
}
```

Licence upstream projektu Real-ESRGAN byla 22. 12. 2026 ověřená jako
BSD-3-Clause. To samo nedokládá identitu binárky/modelu na konkrétním
notebooku; proto jsou povinné hashe. Diagnostika umí volitelný
benchmark 64×64 jen pro ověřený Real-ESRGAN a změří čas; paměť
neměří a hlásí velikosti binárky/modelu. EtsyBrowser Real-ESRGAN
nestahuje ani neinstaluje bez rozhodnutí majitele.

## Tiskové velikosti a kontroly

Výchozí sada se řídí orientací masteru a nastavením
`print_sizes` v `config.json`; volitelně lze zadat přesné tokeny
např. `12x18`, `11x14`. Token mimo orientaci masteru se odmítne,
místo tichého fallbacku na jinou sadu. U každé velikosti se eviduje
rozměr, DPI, sRGB, SHA-256 a podíl ztráty ořezu; ztráta nad 30 %
vytvoří varování. Kontroly kompozice obsahují rozměry/režim masteru,
sRGB, DPI, metriku ostrosti, počty výstupů, členy ZIPu a varování.

## Mockupy

Vlastní syntetické scény nemají externí assety: stěna, podlaha, rám,
pasparta, stín a rostlina jsou vykreslené lokálně přes Pillow.

Šablony uložené v editoru mockupů (`automation/1_Mockup_Sablony/`,
rám kalibrovaný v GUI `/mockups/editor` do
`data/mockup_templates.json`) se při vytváření vybírají jménem přes
`stored_mockup_templates` (bod 143) v kompozici i v mockupech
z masteru; v GUI kandidátů jsou jako zaškrtávátka. Rám se bere
z editoru, takže Muse nemusí posílat cestu ani config. Podmínkou je
licenční evidence v `data/mockup_template_licenses.json` (zdroj,
autor, licence, existující doklad v povolených kořenech, komerční
povolené použití, datum ověření a SHA-256 aktuálního PNG), kterou
lze uložit v editoru šablony nebo přes `mockup_template_save`
s `license_evidence`. `mockup_templates`/`mockup_template_get`
hlásí `license_status`, `usable_for_creation` a `blockers`;
šablona bez doloženého původu/licence (aktuálně starých 13) se
fail-closed odmítne s přesným důvodem a tiše se nenahradí
syntetickou scénou.

Externí šablona mimo editor se použije jen s explicitní evidencí:
cesta šablony, config rámu (`x/y/w/h` nebo čtyři `corners`), zdroj,
autor, licence, doklad, povolené použití, datum ověření a SHA-256
šablony. Mockupy lze z existujícího masteru přidat nebo nahradit
bez nové kompozice.

## Licenční evidence a brána

Po výrobě vzniknou/aktualizují se záznamy `licenses_assets`:

- `generated_image`: automaticky z provenance, kryje finální hashe,
- `font`: kryje SHA-256 finálních i marketingových souborů,
- `upscaler`: kryje SHA-256 finálních i marketingových souborů;
  u Lanczosu je dokladem `composition-candidate-<id>.json` a metoda
  je označená jako ne-AI,
- `mockup`: kryje SHA-256 marketingových souborů; externí šablona
  má navíc vlastní záznam s hashem šablony.

Brána bodu 127 už nekontroluje jen existenci záznamu druhu assetu.
Font a upscaler musí krýt aktuální hashe finálních souborů, mockup
aktuální hashe marketingových souborů a provenance musí krýt obě
sady hashů. Změna finálního nebo marketingového souboru po evidenci
bránu znovu zavře.

## GUI a MCP

GUI: `/manager/candidates` ukazuje stav upscaleru, registr fontů,
formulář registrace fontu a u vybraného kandidáta formuláře
kompozice/tisku a mockupů.

MCP nástroje bodu 127:

- `manager_generation_fonts_list` (R),
- `manager_generation_font_register` (W, dry-run),
- `manager_generation_upscaler_diagnostics` (R, volitelný benchmark),
- `manager_generation_compose_candidate` (W, dry-run plán),
- `manager_generation_mockups_create` (W, dry-run;
  `stored_mockup_templates` = jména šablon z editoru mockupů).
- `mockup_templates` / `mockup_template_get` (R) hlásí u uložených
  šablon rám, poměr, SHA-256, stav licence a použitelnost;
  `mockup_template_save` (W) umí s rámem uložit i `license_evidence`.

Po bodu 127 bylo celkem 195 nástrojů (R88/W82/X18/D7); write klíč viděl 188. Bod 128 přidal další čtyři nástroje a body 132–134 dalších pět; po noční dávce je celkem 204 nástrojů (R94/W83/X20/D7), write klíč má po nasazení vidět 197.
