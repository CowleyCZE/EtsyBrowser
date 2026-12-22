"""MCP nástroje bodu 118: vzdálená aktualizace EtsyBrowseru.

Modul se importuje na konci ``mcp_server.service_layer`` (centrální
integrace), proto z něj importuje dekorátor :func:`mcp_tool`.
Registrace do ``TOOLS``/``TOOL_RISK``/``CONFIRM_TOOLS``/
``OPEN_WORLD_TOOLS`` je centrální podle konstant ``TOOLS_118``,
``RISK_118``, ``CONFIRM_118`` a ``OPEN_WORLD_118`` na konci souboru:
``etsybrowser_system_update`` je X a dvoufázový (dry-run vydá
``confirm_token``, živé provedení bez něj dekorátor odmítne),
``etsybrowser_system_update_status`` je R.

Bezpečnostní zásady:

- žádné parametry příkazu/cesty/větve/remote — remote ``origin``,
  větev ``main`` a repozitář ``gui.core.PROJECT_ROOT`` jsou pevné,
  příkazy běží bez shellu a jen z pevného seznamu git operací,
- aktualizace je výhradně fast-forward (``merge --ff-only``);
  dirty pracovní strom, rozešlá historie i selhaný fetch živé
  provedení odmítnou, žádný reset/force/checkout se nedělá,
- závislosti se instalují (``pip install -r requirements.txt``
  interpretem běžícího serveru) jen při změně ``requirements.txt``
  mezi starým a novým commitem,
- restart služeb ``etsybrowser-mcp`` a ``etsybrowser-gui`` dělá
  odložený detached helper (restart MCP zabije vlastní proces);
  helper je samostatný stdlib skript, parametry dostává přes argv
  a výsledek zapíše atomicky do ``data/system-update-result.json``,
- tajemství se nikdy nevracejí; z dirty stromu se hlásí jen počet
  změněných souborů, ne jejich názvy ani obsah.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gui import core
from mcp_server.service_layer import mcp_tool
from src.logger import setup_logger

logger = setup_logger("mcp_server.tools_system")

# Pevné cíle aktualizace — záměrně žádné parametry nástrojů.
REMOTE = "origin"
BRANCH = "main"
SERVICES = ("etsybrowser-mcp", "etsybrowser-gui")
HEALTH_URL = "http://127.0.0.1:8765/health"
RESULT_RELATIVE_PATH = "data/system-update-result.json"

GIT_TIMEOUT_SECONDS = 120
FETCH_TIMEOUT_SECONDS = 180
PIP_TIMEOUT_SECONDS = 600
MAX_COMMIT_SUBJECTS = 20
_OUTPUT_LIMIT = 4000

# Klíče výsledkového souboru, které smí status nástroj vrátit ven
# (whitelist, aby se ven nedostalo nic cizího z poškozeného souboru).
_RESULT_KEYS = (
    "update_id", "status", "ok", "phase", "old_commit", "new_commit",
    "commits_ahead", "requirements_changed", "requirements_installed",
    "restart_scheduled", "restart_ok", "health_ok", "started_at",
    "finished_at", "error",
)


# ---------------------------------------------------------------------------
# Spouštění příkazů a výsledkový soubor
# ---------------------------------------------------------------------------

def _trim(text: Any) -> str:
    """Ořezaný textový výstup příkazu (bytes/str/None) na rozumnou délku."""
    if text is None:
        return ""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    text = str(text).strip()
    if len(text) > _OUTPUT_LIMIT:
        text = text[:_OUTPUT_LIMIT] + "…"
    return text


def _run(args: list[str],
         timeout: int = GIT_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    """Spustí příkaz bez shellu v kořeni projektu; vrací (kód, stdout, stderr).

    Modul-level funkce, aby ji testy mohly monkeypatchovat falešným
    git scénářem. Chybějící příkaz a timeout nejsou výjimky, ale
    návratové kódy 127/124 s českou zprávou ve stderr — volající
    z nich udělá blocker/chybu, ne traceback.
    """
    try:
        proc = subprocess.run(
            args, cwd=str(core.PROJECT_ROOT), capture_output=True,
            text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return 127, "", (f"příkaz {args[0]} nebyl nalezen; "
                         "nainstaluj ho na notebooku a zkus to znovu")
    except subprocess.TimeoutExpired as exc:
        return 124, _trim(exc.stdout), (
            f"příkaz {' '.join(args[:2])} překročil časový limit "
            f"{timeout} s a byl ukončen")
    except OSError as exc:
        return 126, "", f"příkaz {args[0]} nelze spustit: {exc}"
    return proc.returncode, _trim(proc.stdout), _trim(proc.stderr)


def _git(args: list[str],
         timeout: int = GIT_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    """Git příkaz z pevného seznamu volajících; viz modulový docstring."""
    return _run(["git", *args], timeout=timeout)


def _result_path() -> Path:
    """Cesta výsledkového souboru aktualizace v datové složce projektu."""
    return Path(core.PROJECT_ROOT) / "data" / "system-update-result.json"


def _now() -> str:
    """Aktuální čas v UTC jako ISO řetězec (sekundová přesnost)."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _write_result(record: dict) -> None:
    """Atomicky zapíše výsledkový soubor (tmp + os.replace, složka data)."""
    path = _result_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (path.name + ".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def _write_result_best_effort(record: dict) -> None:
    """Zápis výsledku, který nesmí přebít původní chybu aktualizace."""
    try:
        _write_result(record)
    except OSError:
        logger.exception("Výsledek aktualizace nelze zapsat do %s",
                         _result_path())


# ---------------------------------------------------------------------------
# Plán aktualizace (dry-run i předkontrola živého provedení)
# ---------------------------------------------------------------------------

def _collect_plan() -> dict:
    """Sestaví plán aktualizace; jediná změna je fetch (aktualizace refu).

    Pracovní strom se nemění. Blockery: chybějící git / nezjistitelný
    HEAD, dirty strom, selhaný fetch, chybějící origin/main,
    ne-fast-forward historie. Když je vše aktuální a čisté, je
    ``ready=True`` a ``note`` říká, že není co aktualizovat.
    """
    plan: dict[str, Any] = {
        "action": "system_update",
        "remote": REMOTE,
        "branch": BRANCH,
        "current_commit": None,
        "available_commit": None,
        "commits_ahead": 0,
        "commit_subjects": [],
        "dirty": False,
        "dirty_files_count": 0,
        "fast_forward_possible": False,
        "requirements_changed": False,
        "already_up_to_date": False,
        "ready": False,
        "blockers": [],
        "warnings": [],
        "note": "",
    }
    blockers: list[str] = plan["blockers"]
    warnings: list[str] = plan["warnings"]

    rc, out, err = _git(["rev-parse", "HEAD"])
    if rc != 0 or not out:
        blockers.append(
            "aktuální commit nelze zjistit (git rev-parse HEAD selhal: "
            f"{err or out or 'prázdný výstup'}); zkontroluj, že je git "
            "nainstalovaný a projekt je git repozitář")
        return plan
    plan["current_commit"] = out.splitlines()[0].strip()

    rc, out, err = _git(["status", "--porcelain"])
    if rc != 0:
        blockers.append(
            "stav pracovního stromu nelze zjistit (git status selhal: "
            f"{err or 'bez podrobností'}); aktualizace se neprovádí")
    else:
        dirty_lines = [line for line in out.splitlines() if line.strip()]
        plan["dirty_files_count"] = len(dirty_lines)
        plan["dirty"] = bool(dirty_lines)
        if dirty_lines:
            blockers.append(
                f"pracovní strom není čistý ({len(dirty_lines)} "
                "změněných souborů); aktualizace se neprovádí, změny "
                "nejdřív ručně commitni nebo ukliď na notebooku")

    rc, out, err = _git(["fetch", REMOTE, BRANCH],
                        timeout=FETCH_TIMEOUT_SECONDS)
    if rc != 0:
        blockers.append(
            f"git fetch {REMOTE} {BRANCH} selhal: "
            f"{err or out or 'bez podrobností'}; zkontroluj připojení "
            "a přístup k remote, dostupný commit může být zastaralý")

    rc, out, err = _git(["rev-parse", f"{REMOTE}/{BRANCH}"])
    if rc != 0 or not out:
        blockers.append(
            f"commit {REMOTE}/{BRANCH} nelze zjistit: "
            f"{err or 'bez podrobností'}")
        return plan
    plan["available_commit"] = out.splitlines()[0].strip()

    rc, _out, err = _git(["merge-base", "--is-ancestor", "HEAD",
                          f"{REMOTE}/{BRANCH}"])
    if rc == 0:
        plan["fast_forward_possible"] = True
    elif rc == 1:
        plan["fast_forward_possible"] = False
    else:
        blockers.append(
            "fast-forward nelze ověřit (git merge-base selhal: "
            f"{err or 'bez podrobností'}); aktualizace se neprovádí")

    rc, out, err = _git(["rev-list", "--count",
                         f"HEAD..{REMOTE}/{BRANCH}"])
    if rc != 0:
        blockers.append(
            "počet dostupných commitů nelze zjistit (git rev-list "
            f"selhal: {err or 'bez podrobností'})")
    else:
        try:
            plan["commits_ahead"] = max(0, int(out.splitlines()[0]))
        except (ValueError, IndexError):
            blockers.append(
                f"počet dostupných commitů nelze přečíst z výstupu "
                f"git rev-list: {out!r}")

    if not plan["fast_forward_possible"] and \
            plan["current_commit"] != plan["available_commit"]:
        blockers.append(
            f"{REMOTE}/{BRANCH} není fast-forward následníkem HEAD "
            "(historie se rozešla, nebo má lokální větev vlastní "
            "commity); automatický merge/reset se nedělá, vyřeš to "
            "ručně na notebooku")

    if plan["commits_ahead"] > 0:
        rc, out, err = _git(["log", "--oneline",
                             f"HEAD..{REMOTE}/{BRANCH}"])
        if rc != 0:
            warnings.append(
                "předměty dostupných commitů nelze načíst (git log "
                f"selhal: {err or 'bez podrobností'})")
        else:
            subjects = [line.strip() for line in out.splitlines()
                        if line.strip()]
            plan["commit_subjects"] = subjects[:MAX_COMMIT_SUBJECTS]
            if len(subjects) > MAX_COMMIT_SUBJECTS:
                warnings.append(
                    f"zobrazeno jen prvních {MAX_COMMIT_SUBJECTS} "
                    f"z {plan['commits_ahead']} dostupných commitů")

        rc, out, err = _git(["diff", "--name-only", "HEAD",
                             f"{REMOTE}/{BRANCH}"])
        if rc != 0:
            blockers.append(
                "změněné soubory nelze zjistit (git diff selhal: "
                f"{err or 'bez podrobností'}); bez ověření "
                "requirements.txt se aktualizace neprovádí")
        else:
            changed = {line.strip() for line in out.splitlines()
                       if line.strip()}
            plan["requirements_changed"] = "requirements.txt" in changed
            if plan["requirements_changed"]:
                warnings.append(
                    "mezi commity se změnil requirements.txt; živé "
                    "provedení po merge spustí pip install -r "
                    "requirements.txt (může trvat několik minut)")
        warnings.append(
            "živé provedení restartuje služby "
            + " a ".join(SERVICES)
            + "; spojení s MCP serverem se na chvíli přeruší a "
            "výsledek se ověřuje přes etsybrowser_system_update_status "
            "a etsybrowser_health")

    plan["already_up_to_date"] = (
        plan["commits_ahead"] == 0
        and plan["current_commit"] == plan["available_commit"])
    plan["ready"] = not blockers
    if plan["already_up_to_date"] and plan["ready"]:
        plan["note"] = ("EtsyBrowser je aktuální, není co "
                        "aktualizovat; živé provedení nic nezmění "
                        "ani nerestartuje služby.")
    elif plan["ready"]:
        plan["note"] = (
            f"Dostupných {plan['commits_ahead']} commitů; živé "
            "provedení vyžaduje confirm_token z tohoto dry-runu a "
            "výslovný pokyn majitele.")
    return plan


# ---------------------------------------------------------------------------
# Odložený restart služeb (helper mimo proces MCP serveru)
# ---------------------------------------------------------------------------

# Samostatný stdlib skript: nesmí importovat kód repozitáře (ten se
# právě aktualizoval) a parametry dostává jen přes argv
# (update_id, cesta výsledkového souboru) — žádná vkládaná data.
# Předběžný záznam s old/new commitem už ve výsledkovém souboru je;
# helper ho doplní o restart_ok/health_ok a přepíše atomicky.
_RESTART_HELPER_SCRIPT = r"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime

SERVICES = ["etsybrowser-mcp", "etsybrowser-gui"]
HEALTH_URL = "http://127.0.0.1:8765/health"


def write_result(path, record):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(record, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def main():
    update_id = sys.argv[1]
    path = sys.argv[2]
    record = {}
    try:
        with open(path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict) and \
                loaded.get("update_id") == update_id:
            record = loaded
    except (OSError, ValueError):
        record = {}
    record.setdefault("update_id", update_id)
    record.setdefault("old_commit", None)
    record.setdefault("new_commit", None)

    restart_ok = False
    health_ok = False
    error = ""
    try:
        # Nech MCP server doručit odpověď, než ho restart zabije.
        time.sleep(3)
        proc = subprocess.run(
            ["systemctl", "--user", "restart"] + SERVICES,
            capture_output=True, text=True, timeout=120, check=False)
        restart_ok = proc.returncode == 0
        if not restart_ok:
            detail = (proc.stderr or proc.stdout or "").strip()[:1000]
            error = ("systemctl --user restart "
                     + " ".join(SERVICES)
                     + " selhal (kód %d)%s"
                     % (proc.returncode,
                        ": " + detail if detail else ""))
        deadline = time.monotonic() + 60
        last_error = ""
        while True:
            try:
                with urllib.request.urlopen(HEALTH_URL,
                                            timeout=2) as resp:
                    health_ok = resp.status == 200
            except Exception as exc:  # health ještě neběží
                health_ok = False
                last_error = "%s: %s" % (type(exc).__name__, exc)
            if health_ok or time.monotonic() >= deadline:
                break
            time.sleep(2)
        if not health_ok and not error:
            error = ("health endpoint " + HEALTH_URL
                     + " do 60 s po restartu neodpověděl OK"
                     + (" (" + last_error + ")" if last_error else ""))
    except Exception as exc:
        error = "%s: %s" % (type(exc).__name__, exc)

    ok = restart_ok and health_ok
    record.update({
        "status": "completed" if ok else "failed",
        "ok": ok,
        "phase": "hotovo" if ok else ("restart" if not restart_ok
                                      else "health"),
        "restart_scheduled": True,
        "restart_ok": restart_ok,
        "health_ok": health_ok,
        "finished_at": datetime.now(UTC).isoformat(
            timespec="seconds"),
        "error": error,
    })
    write_result(path, record)


if __name__ == "__main__":
    main()
"""


def _schedule_restart(update_id: str) -> None:
    """Naplánuje odložený restart služeb detached helper procesem.

    Restart ``etsybrowser-mcp`` zabije vlastní proces, proto helper
    běží odděleně: přednostně jako transientní systemd jednotka přes
    ``systemd-run --user`` (mimo cgroup služby, restart ho nezabije),
    jinak detached proces (``start_new_session=True``). Počká 3 s,
    restartuje obě služby, polluje health endpoint a výsledek zapíše
    do výsledkového souboru. Předběžný záznam s old/new commitem musí
    být ve výsledkovém souboru zapsaný předem.
    """
    if shutil.which("systemctl") is None:
        raise RuntimeError(
            "systemctl není na notebooku dostupný; služby restartuj "
            "ručně: systemctl --user restart " + " ".join(SERVICES))
    helper = [sys.executable, "-c", _RESTART_HELPER_SCRIPT,
              update_id, str(_result_path())]
    if shutil.which("systemd-run") is not None:
        try:
            proc = subprocess.run(
                ["systemd-run", "--user", "--collect",
                 f"--unit=etsybrowser-update-{update_id}",
                 "--working-directory=" + str(core.PROJECT_ROOT),
                 *helper],
                capture_output=True, text=True, timeout=30, check=False)
            if proc.returncode == 0:
                return
            logger.warning(
                "systemd-run helper selhal (%s), zkouším detached proces",
                (proc.stderr or proc.stdout or "").strip()[:200])
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("systemd-run helper selhal (%s), zkouším "
                           "detached proces", exc)
    try:
        subprocess.Popen(
            helper,
            cwd=str(core.PROJECT_ROOT),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
            close_fds=True)
    except OSError as exc:
        raise RuntimeError(
            f"odložený restart služeb nelze naplánovat: {exc}; "
            "služby restartuj ručně: systemctl --user restart "
            + " ".join(SERVICES)) from exc


# ---------------------------------------------------------------------------
# Nástroje bodu 118
# ---------------------------------------------------------------------------

@mcp_tool("etsybrowser_system_update")
def etsybrowser_system_update(dry_run: bool = True,
                              confirm_token: str = "",
                              idempotency_key: str = "") -> dict:
    """Aktualizuje EtsyBrowser z origin/main (X, dvoufázově, bod 118).

    ``dry_run=True`` (výchozí) jen fetchne a vrátí plán: aktuální a
    dostupný commit, počet a předměty commitů, dirty stav (jen
    počet souborů), fast-forward, změnu requirements.txt, blockery
    a varování; pracovní strom nemění a dekorátor vydá
    ``confirm_token``. Živé provedení (``dry_run=False`` +
    ``confirm_token``, jen na výslovný pokyn majitele) znovu ověří
    čistý strom a fast-forward, provede ``merge --ff-only``, při
    změně requirements.txt nainstaluje závislosti a naplánuje
    odložený restart služeb etsybrowser-mcp a etsybrowser-gui;
    výsledek se ověřuje přes ``etsybrowser_system_update_status``
    a ``etsybrowser_health``. Žádné parametry příkazu/cesty/větve.
    """
    if dry_run:
        plan = _collect_plan()
        plan["dry_run"] = True
        return plan

    update_id = (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                 + "-" + secrets.token_hex(4))
    record: dict[str, Any] = {
        "update_id": update_id,
        "status": "running",
        "ok": None,
        "phase": "předkontrola",
        "old_commit": None,
        "new_commit": None,
        "commits_ahead": 0,
        "requirements_changed": False,
        "requirements_installed": False,
        "restart_scheduled": False,
        "restart_ok": None,
        "health_ok": None,
        "started_at": _now(),
        "finished_at": None,
        "error": "",
    }
    try:
        plan = _collect_plan()
        record["old_commit"] = plan["current_commit"]
        record["new_commit"] = plan["available_commit"]
        record["commits_ahead"] = plan["commits_ahead"]
        record["requirements_changed"] = plan["requirements_changed"]
        if plan["blockers"]:
            raise RuntimeError(
                "aktualizace se neprovádí: "
                + "; ".join(plan["blockers"]))
        if plan["already_up_to_date"] or plan["commits_ahead"] == 0:
            record.update({
                "status": "already_up_to_date",
                "ok": True,
                "phase": "hotovo",
                "finished_at": _now(),
            })
            _write_result(record)
            logger.info("Aktualizace %s: už aktuální (%s), bez restartu",
                        update_id, plan["current_commit"])
            return {
                "dry_run": False,
                "update_id": update_id,
                "already_up_to_date": True,
                "old_commit": plan["current_commit"],
                "new_commit": plan["available_commit"],
                "current_commit": plan["current_commit"],
                "commits_ahead": 0,
                "requirements_changed": False,
                "requirements_installed": False,
                "restart_scheduled": False,
                "note": ("EtsyBrowser už je na dostupném commitu; "
                         "nic se neměnilo a služby se nerestartují."),
            }

        record["phase"] = "merge"
        rc, out, err = _git(["merge", "--ff-only",
                             f"{REMOTE}/{BRANCH}"])
        if rc != 0:
            raise RuntimeError(
                f"git merge --ff-only {REMOTE}/{BRANCH} selhal: "
                f"{err or out or 'bez podrobností'}; žádný reset ani "
                "force se nedělal, stav zkontroluj ručně na notebooku")
        rc, out, err = _git(["rev-parse", "HEAD"])
        actual = out.splitlines()[0].strip() if rc == 0 and out else None
        if actual != plan["available_commit"]:
            raise RuntimeError(
                "po merge HEAD neodpovídá dostupnému commitu "
                f"({actual or 'nezjištěno'} != "
                f"{plan['available_commit']}); restart se neplánuje, "
                "stav zkontroluj ručně na notebooku")

        if plan["requirements_changed"]:
            record["phase"] = "pip"
            rc, out, err = _run(
                [sys.executable, "-m", "pip", "install",
                 "-r", "requirements.txt"],
                timeout=PIP_TIMEOUT_SECONDS)
            if rc != 0:
                raise RuntimeError(
                    "instalace závislostí selhala (pip install -r "
                    f"requirements.txt, kód {rc}): "
                    f"{err or out or 'bez podrobností'}; kód už je "
                    f"aktualizovaný na {plan['available_commit']}, "
                    "ale služby se nerestartují — závislosti doinstaluj "
                    "ručně a pak služby restartuj")
            record["requirements_installed"] = True

        # Předběžný záznam pro helper (old/new commit) před restartem.
        record.update({
            "status": "restart_scheduled",
            "phase": "restart",
            "restart_scheduled": True,
        })
        _write_result(record)
        try:
            _schedule_restart(update_id)
        except RuntimeError as exc:
            raise RuntimeError(
                f"kód je aktualizovaný na {plan['available_commit']}, "
                f"ale {exc}") from exc
        logger.info("Aktualizace %s: %s -> %s, restart naplánován",
                    update_id, plan["current_commit"],
                    plan["available_commit"])
        return {
            "dry_run": False,
            "update_id": update_id,
            "already_up_to_date": False,
            "old_commit": plan["current_commit"],
            "new_commit": plan["available_commit"],
            "current_commit": plan["available_commit"],
            "commits_ahead": plan["commits_ahead"],
            "commit_subjects": plan["commit_subjects"],
            "requirements_changed": plan["requirements_changed"],
            "requirements_installed": record["requirements_installed"],
            "restart_scheduled": True,
            "services": list(SERVICES),
            "note": ("Merge hotový, restart služeb je naplánovaný "
                     "(spojení se na chvíli přeruší). Počkej zhruba "
                     "minutu a ověř výsledek přes "
                     "etsybrowser_system_update_status (restart_ok a "
                     "health_ok) a etsybrowser_health (commit)."),
        }
    except RuntimeError as exc:
        record.update({
            "status": "failed",
            "ok": False,
            "finished_at": _now(),
            "error": str(exc),
        })
        _write_result_best_effort(record)
        logger.warning("Aktualizace %s selhala ve fázi %s: %s",
                       update_id, record["phase"], exc)
        raise
    except Exception as exc:  # ven jen česká RuntimeError
        record.update({
            "status": "failed",
            "ok": False,
            "finished_at": _now(),
            "error": f"{type(exc).__name__}: {exc}",
        })
        _write_result_best_effort(record)
        raise RuntimeError(
            f"aktualizace selhala ve fázi {record['phase']}: {exc}"
        ) from exc


@mcp_tool("etsybrowser_system_update_status")
def etsybrowser_system_update_status() -> dict:
    """Stav poslední vzdálené aktualizace (R, bod 118).

    Čte ``data/system-update-result.json`` (chybí-li, ``last_update``
    je None), přidá aktuální HEAD a zda odpovídá novému commitu
    poslední aktualizace. Nic nemění, nefetchuje, žádná tajemství.
    """
    path = _result_path()
    last_update: dict | None = None
    result_error = ""
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            loaded = None
            result_error = (f"výsledkový soubor aktualizace nelze "
                            f"přečíst: {exc}")
        if isinstance(loaded, dict):
            last_update = {key: loaded.get(key) for key in _RESULT_KEYS}
        elif loaded is not None:
            result_error = ("výsledkový soubor aktualizace nemá "
                            "očekávaný tvar (JSON objekt)")
    rc, out, _err = _git(["rev-parse", "HEAD"])
    current_commit = out.splitlines()[0].strip() \
        if rc == 0 and out else None
    new_commit = last_update.get("new_commit") if last_update else None
    matches = (current_commit == new_commit) \
        if current_commit and new_commit else None
    result: dict[str, Any] = {
        "last_update": last_update,
        "current_commit": current_commit,
        "matches_last_new_commit": matches,
        "result_file": RESULT_RELATIVE_PATH,
    }
    if result_error:
        result["result_file_error"] = result_error
    if last_update and last_update.get("status") == "restart_scheduled":
        result["note"] = ("restart služeb je naplánovaný, nebo helper "
                          "ještě nedopsal výsledek; počkej a zkontroluj "
                          "znovu, případně ověř etsybrowser_health")
    return result


# ---------------------------------------------------------------------------
# Registrace bodu 118 (centrální integraci dělá koordinátor)
# ---------------------------------------------------------------------------

TOOLS_118: dict[str, Any] = {
    "etsybrowser_system_update": etsybrowser_system_update,
    "etsybrowser_system_update_status": etsybrowser_system_update_status,
}

RISK_118: dict[str, str] = {
    "etsybrowser_system_update": "X",
    "etsybrowser_system_update_status": "R",
}

# Dvoufázové potvrzení: živá aktualizace jen s confirm_tokenem
# z dry-runu (dekorátor po integraci do access.py).
CONFIRM_118 = frozenset({"etsybrowser_system_update"})

# Fetch sahá na síť (remote origin).
OPEN_WORLD_118 = frozenset({"etsybrowser_system_update"})
