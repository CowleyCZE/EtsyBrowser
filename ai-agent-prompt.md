# AI Agent Prompt — ZASTARALÝ

Tento soubor je nahrazen:

- **`PROJECT_INSTRUCTION.md`** — kompletní pracovní pravidla AI agenta (zdroj pravdy).
- **`AI-INSTRUKCE.md`** — provozní prompt pro vkládání do AI platformy/CLI.

Pro autonomní zpracování `opravy-todo.md` se řiď výhradně těmito dvěma soubory.
Hlavní rozdíly oproti původnímu promptu: práce přímo na větvi `main` (žádné větve/PR),
povinné testy + ruff před pushem, pravidla pro rozhodnutí uživatele (3 dotazy) a pro
delegaci nedokončitelných bodů AI v CLI (3 body, jeden prompt).
