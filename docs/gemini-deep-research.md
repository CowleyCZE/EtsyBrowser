# Gemini Deep Research — ruční rešerše zdarma (bod 144)

Gemini Deep Research je zapojená jako **ruční bezplatný zdroj rešerší**,
ne jako API: API agent Deep Research je placený a rozpočet projektu je
0 €. EtsyBrowser proto jen (1) vygeneruje zadání a (2) importuje hotovou
zprávu do databáze řídicí vrstvy (`research_runs`,
`source='gemini_deep_research'`). Samotný běh rešerše dělá majitel ručně
v prohlížeči. Žádný API klíč, žádná automatizace prohlížeče ani
scraping.

## Postup krok za krokem (pro začátečníka)

1. V GUI EtsyBrowseru otevři **Rešerše (Gemini)**
   (`/manager/research`).
2. V části **1. Vygenerovat zadání** vyber šablonu:
   - **Trendy wall-artu** — co právě roste na evropském trhu,
   - **Konkurence** — kdo prodává podobný wall-art a za kolik,
   - **SEO a nika** — klíčová slova, titulky a nedostatečně
     obsloužené niky.
3. Vyplň **Téma / dotaz** (např. „japandi botanical wall art pro
   obývací pokoj“). Trh a jazyk můžeš nechat předvyplněné (Evropa,
   angličtina pro Etsy SEO + české shrnutí).
4. Klikni na **Vygenerovat zadání** a pak na **Zkopírovat zadání**.
5. Otevři aplikaci **Gemini** ve svém prohlížeči, zapni režim
   **Deep Research**, vlož zkopírované zadání a odešli ho. Gemini
   nejdřív ukáže plán rešerše — zkontroluj ho a potvrď spuštění.
6. Počkej, až Deep Research doběhne (typicky několik minut). Zprávu
   si přečti a zkontroluj zdroje.
7. Zprávu přenes zpět do EtsyBrowseru jedním ze dvou způsobů:
   - **vložením textu**: v Gemini zprávu zkopíruj a vlož ji do pole
     **Text zprávy** v části **2. Importovat hotovou zprávu**, nebo
   - **souborem**: v Gemini zprávu exportuj do Google Docs, dokument
     stáhni jako Markdown/text (`.md`/`.txt`) a soubor nahraj polem
     **…nebo soubor exportu**. Když vyplníš obojí, použije se soubor.
8. Zkontroluj **Dotaz / téma**, **Datum rešerše** (den, kdy rešerše
   běžela) a **Šablonu**, pak klikni na **Uložit rešerši**.
9. Uložená rešerše se objeví v seznamu **Uložené Gemini rešerše**
   dole na stránce. Opakovaný import téže zprávy duplicitu nevytvoří.
   Zpráva bez URL zdrojů se uloží, ale označí se ⚠ — citace pak
   doplň a ověř ručně.

Stejné umí i Muse přes MCP nástroje
`manager_gemini_research_prompt` (zadání),
`manager_gemini_research_import` (import zprávy, s `dry_run`) a
`manager_gemini_research_list` (seznam uložených rešerší). Běh
v Gemini ale vždy dělá majitel ručně.

## Limity free plánu

- Deep Research je na free účtu dostupná, ale limit **není pevný
  počet běhů**: je sdílený s ostatním používáním Gemini, obnovuje se
  zhruba po 5 hodinách a platí i týdenní strop. Když limit dojde,
  Gemini další běh odmítne nebo nabídne slabší model — počkej na
  obnovu, nic se neplatí.
- Dostupnost a limity se mohou měnit; před prvním použitím ověř, že
  tvůj free účet Deep Research nabízí.
- Zpráva může být dlouhá; import přijme max 200 000 znaků.

## Soukromí a bezpečnost

- Do Gemini **neposílej citlivá data**: žádná hesla, klíče, osobní
  údaje zákazníků, nepublikované obchodní plány ani interní čísla.
  Zadání generované EtsyBrowserem citlivá data neobsahuje — hlídej
  hlavně téma, které vyplňuješ sám.
- Text zprávy se ukládá jen lokálně do databáze řídicí vrstvy
  (sloupec `parameters` v `research_runs`), nikam se neodesílá.

## Ověření před použitím

- Výstupy Deep Research mohou obsahovat chyby a **neplatné citace**.
  Před použitím v SEO nebo výrobě ověř klíčová tvrzení a URL zdrojů
  ručně; zadání proto citace a datum vyžaduje povinně.
- Rešerše je jen podklad pro rozhodování. **Nenahrazuje licenční
  evidenci ani schválení výroby majitelem** a není to právní rada
  k autorským právům.
- Ceny, poptávku a objemy vyhledávání ze zprávy ber jako odhady,
  dokud je nepotvrdí vlastní data obchodu (analytika, snapshoty).
