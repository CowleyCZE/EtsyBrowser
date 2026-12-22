"""Body 117–119: přenos souborů, vzdálená aktualizace, akceptace.

117: chunk upload/download/preview nad tmp prostředím vč. traversal,
zip-slip, limitů a shody hashe. 118: system_update s falešným git
scénářem (dirty, ne-ff, expirace confirm tokenu). 119: akceptační
scénář jen přes MCP nástroje s mocky (nic živého, žádná síť).
"""

import base64
import hashlib
import io
import json
import zipfile

import pytest
from PIL import Image

FOLDER = "SP-261222-01-S_Test"
SKU = "SP-261222-01-S"


def _png_bytes(color="red", size=(120, 90)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Tmp DB + sklad + fronta + projekt; žádná reálná data majitele."""
    from gui import core, tasks
    from manager import db, opportunities
    from src import jobs

    db_path = tmp_path / "manager.db"
    monkeypatch.setenv("MANAGER_DB_PATH", str(db_path))
    monkeypatch.setenv("MCP_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("MCP_IDEMPOTENCY_PATH",
                       str(tmp_path / "idempotency.json"))
    db.migrate(db_path)
    conn = db.connect(db_path)
    try:
        idea_id = opportunities.create_idea(conn, title="Test idea")
        product_id = conn.execute(
            "INSERT INTO products (sku, name, idea_id) VALUES (?, 'Test', ?)",
            (SKU, idea_id)).lastrowid
        conn.execute(
            "INSERT INTO listings (product_id, etsy_listing_id, title,"
            " price, state, files_uploaded)"
            " VALUES (?, 555000111, 'Test', 5.90, 'active', 1)",
            (product_id,))
        conn.commit()
    finally:
        conn.close()

    warehouse = tmp_path / "warehouse"
    meta_dir = warehouse / "Singles" / FOLDER / "03_Metadata"
    meta_dir.mkdir(parents=True)
    (warehouse / "Bundles").mkdir(parents=True)
    (meta_dir / "listing_data.json").write_text(json.dumps({
        "sku": SKU, "title": "Test Wall Art", "description": "Popis",
        "seo_tags": ["wall art"],
        "pricing": {"amount": 5.90, "currency": "EUR"},
        "etsy_listing_id": 555000111, "files_uploaded": True,
    }), encoding="utf-8")
    delivery = warehouse / "Singles" / FOLDER / "01_Delivery"
    delivery.mkdir(parents=True)
    (delivery / "print.png").write_bytes(_png_bytes("green"))

    queue_root = tmp_path / "queue"
    to_edit = queue_root / "_To_Edit"
    to_edit.mkdir(parents=True)
    (to_edit / "art1.png").write_bytes(_png_bytes("red", (400, 300)))

    config = {"paths": {"warehouse": str(warehouse),
                        "input_queue": str(queue_root),
                        "archive": str(tmp_path / "archive")}}
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setattr(core, "CONFIG_PATH", config_path)
    monkeypatch.setattr(core, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(core, "PROJECT_ROOT", tmp_path)
    core.apply_paths(config)
    monkeypatch.setattr(tasks, "PROMPTS_PATH", tmp_path / "prompts.json")
    monkeypatch.setattr(tasks, "RESEARCH_DIR", tmp_path / "research")
    (tmp_path / "research").mkdir()
    monkeypatch.setenv("MANAGER_WAREHOUSE_DIR", str(warehouse))

    manager = jobs.JobManager(history_path=tmp_path / "history.json",
                              log_dir=tmp_path / "logs")
    monkeypatch.setattr(jobs, "get_manager", lambda: manager)
    return {"tmp": tmp_path, "db_path": db_path,
            "product_id": product_id, "warehouse": warehouse,
            "queue": to_edit, "jobs": manager}


def call(tool_name, **arguments):
    from mcp_server import service_layer

    return service_layer.call_tool(tool_name, arguments)


def _upload(target, filename, data, **extra):
    """Celý chunk upload přes MCP nástroje; vrací výsledek commitu."""
    begin = call("file_upload_begin", target=target, filename=filename,
                 total_size=len(data), sha256=_sha(data), **extra)
    assert begin.ok, begin.error
    session = begin.data["session_id"]
    chunk_size = begin.data["chunk_size"]
    for index in range(begin.data["chunk_count"]):
        chunk = data[index * chunk_size:(index + 1) * chunk_size]
        result = call(
            "file_upload_chunk", session_id=session, index=index,
            data_base64=base64.b64encode(chunk).decode("ascii"),
            chunk_sha256=_sha(chunk))
        assert result.ok, result.error
    return call("file_upload_commit", session_id=session)


# --- 117: přenos souborů ----------------------------------------------------

def test_117_upload_fronta_download_preview_hash(env):
    data = _png_bytes("purple", (300, 200))
    commit = _upload("queue", "nove.png", data)
    assert commit.ok, commit.error
    assert (env["queue"] / "nove.png").read_bytes() == data

    download = call("file_download", root="queue",
                    relative_path="nove.png", offset=0, limit=100)
    assert download.ok, download.error
    assert download.data["sha256"] == _sha(data)
    assert base64.b64decode(download.data["data_base64"]) == data[:100]
    assert download.data["eof"] is False
    rest = call("file_download", root="queue", relative_path="nove.png",
                offset=download.data["next_offset"], limit=1024 * 1024)
    assert rest.ok and rest.data["eof"] is True

    preview = call("file_preview", root="queue", relative_path="nove.png",
                   max_side=64)
    assert preview.ok, preview.error
    assert preview.data["media_type"] == "image/jpeg"
    assert preview.data["original_width"] == 300
    assert preview.data["width"] <= 64

    listing = call("file_list", root="queue")
    assert listing.ok
    names = {item["path"] for item in listing.data["items"]}
    assert {"art1.png", "nove.png"} <= names


def test_117_traversal_denylist_limity_hash(env):
    (env["tmp"] / ".env").write_text("TAJNE=1", encoding="utf-8")
    assert not call("file_download", root="queue",
                    relative_path="../.env").ok
    assert not call("file_download", root="warehouse",
                    relative_path="../../.env").ok
    assert not call("file_list", root="queue",
                    relative_path="..").ok
    assert not call("file_download", root="etc",
                    relative_path="passwd").ok
    # Denylist tajemství i uvnitř povoleného kořene.
    (env["queue"] / ".env").write_text("TAJNE=1", encoding="utf-8")
    assert not call("file_download", root="queue",
                    relative_path=".env").ok
    assert not call("file_upload_begin", target="queue",
                    filename=".env", total_size=10,
                    sha256=_sha(b"0123456789")).ok
    # Spustitelný typ a překročení limitu odmítnuty už v begin.
    assert not call("file_upload_begin", target="imports",
                    filename="skript.py", total_size=10,
                    sha256=_sha(b"0123456789")).ok
    assert not call("file_upload_begin", target="imports",
                    filename="velky.zip", total_size=101 * 1024 * 1024,
                    sha256=_sha(b"x")).ok
    assert not call("file_download", root="queue",
                    relative_path="art1.png", limit=2 * 1024 * 1024).ok
    # Špatný hash celku: commit odmítne, soubor v cíli nevznikne.
    data = _png_bytes("black")
    begin = call("file_upload_begin", target="queue",
                 filename="spatny.png", total_size=len(data),
                 sha256=_sha(b"jina data"))
    assert begin.ok, begin.error
    session = begin.data["session_id"]
    assert call("file_upload_chunk", session_id=session, index=0,
                data_base64=base64.b64encode(data).decode("ascii"),
                chunk_sha256=_sha(data)).ok
    assert not call("file_upload_commit", session_id=session).ok
    assert not (env["queue"] / "spatny.png").exists()
    assert call("file_upload_abort", session_id=session).ok


def test_117_zip_slip_a_extract(env):
    evil = io.BytesIO()
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr("../unik.txt", "x")
    commit = _upload("imports", "evil.zip", evil.getvalue(),
                     extract=True)
    assert not commit.ok
    assert not (env["tmp"] / "unik.txt").exists()

    good = io.BytesIO()
    with zipfile.ZipFile(good, "w") as archive:
        archive.writestr("poznamka.txt", "ahoj")
        archive.writestr("obraz.png", _png_bytes("blue"))
    commit = _upload("imports", "balicek.zip", good.getvalue(),
                     extract=True)
    assert commit.ok, commit.error
    extracted = env["tmp"] / "data" / "imports" / "balicek"
    assert (extracted / "poznamka.txt").read_text(
        encoding="utf-8") == "ahoj"
    assert (extracted / "obraz.png").exists()


# --- 118: vzdálená aktualizace ----------------------------------------------

def _fake_git(monkeypatch, *, dirty=False, ff=True, ahead=2,
              requirements=False):
    """Falešný git scénář pro tools_system._run; vrací seznam příkazů."""
    from mcp_server import tools_system

    calls = []
    state = {"head": "aaa111"}

    def fake_run(args, timeout=120):
        calls.append(list(args))
        if args[:2] == ["git", "rev-parse"] and args[2] == "HEAD":
            return 0, state["head"], ""
        if args[:2] == ["git", "rev-parse"]:
            return 0, "bbb222", ""
        if args[:2] == ["git", "status"]:
            return 0, (" M soubor.py" if dirty else ""), ""
        if args[:2] == ["git", "fetch"]:
            return 0, "", ""
        if args[:2] == ["git", "merge-base"]:
            return (0 if ff else 1), "", ""
        if args[:2] == ["git", "rev-list"]:
            return 0, str(ahead), ""
        if args[:2] == ["git", "log"]:
            return 0, "bbb222 novy commit", ""
        if args[:2] == ["git", "diff"]:
            return 0, ("requirements.txt" if requirements
                       else "README.md"), ""
        if args[:2] == ["git", "merge"]:
            state["head"] = "bbb222"
            return 0, "Fast-forward", ""
        if "-m" in args and "pip" in args:
            return 0, "ok", ""
        return 1, "", "neznamy prikaz"

    monkeypatch.setattr(tools_system, "_run", fake_run)
    restarts = []
    monkeypatch.setattr(tools_system, "_schedule_restart",
                        lambda update_id: restarts.append(update_id))
    return calls, restarts


def test_118_system_update_dirty_neff_expirace(env, monkeypatch):
    from mcp_server import access

    _fake_git(monkeypatch, dirty=True)
    dry = call("etsybrowser_system_update", dry_run=True)
    assert dry.ok, dry.error
    assert dry.data["ready"] is False
    assert any("čistý" in b for b in dry.data["blockers"])
    token = dry.data["confirm_token"]
    live = call("etsybrowser_system_update", dry_run=False,
                confirm_token=token)
    assert not live.ok  # dirty tree živé provedení odmítne

    _fake_git(monkeypatch, ff=False)
    dry = call("etsybrowser_system_update", dry_run=True)
    assert dry.ok and dry.data["ready"] is False
    assert any("fast-forward" in b for b in dry.data["blockers"])

    # Expirovaný confirm token dekorátor odmítne.
    _fake_git(monkeypatch)
    dry = call("etsybrowser_system_update", dry_run=True)
    assert dry.ok and dry.data["ready"] is True
    token = dry.data["confirm_token"]
    for entry in access._confirm_tokens.values():
        entry["expires"] = 0
    live = call("etsybrowser_system_update", dry_run=False,
                confirm_token=token)
    assert not live.ok


def test_118_system_update_zive_a_status(env, monkeypatch):
    calls, restarts = _fake_git(monkeypatch, requirements=True)
    dry = call("etsybrowser_system_update", dry_run=True)
    assert dry.ok, dry.error
    assert dry.data["commits_ahead"] == 2
    assert dry.data["requirements_changed"] is True
    live = call("etsybrowser_system_update", dry_run=False,
                confirm_token=dry.data["confirm_token"])
    assert live.ok, live.error
    assert live.data["new_commit"] == "bbb222"
    assert live.data["requirements_installed"] is True
    assert live.data["restart_scheduled"] is True
    assert restarts == [live.data["update_id"]]
    assert any(args[:2] == ["git", "merge"] for args in calls)
    assert any("pip" in args for args in calls)

    status = call("etsybrowser_system_update_status")
    assert status.ok, status.error
    assert status.data["current_commit"] == "bbb222"
    assert status.data["matches_last_new_commit"] is True


# --- 119: akceptační scénář s mocky -----------------------------------------

def test_119_akceptacni_scenar_jen_pres_mcp(env, monkeypatch):
    from gui import mockups

    # 1) Health.
    health = call("etsybrowser_health")
    assert health.ok, health.error
    assert health.data["tools_visible"] == 195

    # 2) Import výzkumu.
    research = call("research_import", text=json.dumps(
        {"bundle_theme": "Boho Sun", "style": "warm neutrals"}))
    assert research.ok, research.error
    assert research.data["research_id"]

    # 3) Výroba bundle: dry-run plán (živé generování = kvóta, mock).
    plan = call("generation_bundle_start", theme="Boho Sun",
                dry_run=True)
    assert plan.ok, plan.error

    # 4) Přenos souboru do fronty a zpět bez GUI/Drive.
    data = _png_bytes("orange", (200, 150))
    commit = _upload("queue", "akceptace.png", data)
    assert commit.ok, commit.error
    download = call("file_download", root="queue",
                    relative_path="akceptace.png",
                    limit=1024 * 1024)
    assert download.ok and download.data["sha256"] == _sha(data)

    # 5) Mockupy z explicitního zdroje (šablona a render mockované).
    monkeypatch.setattr(mockups, "list_templates",
                        lambda: [{"name": "t1.png"}])
    template_file = env["tmp"] / "t1.png"
    template_file.write_bytes(_png_bytes("white", (200, 150)))
    monkeypatch.setattr(mockups, "template_path",
                        lambda name: template_file)
    monkeypatch.setattr(mockups, "template_config",
                        lambda name: {"category": "wall", "mode": "rect",
                                      "points": [[10, 10], [190, 140]]})
    monkeypatch.setattr(
        "automation.super_robot.render_mockup",
        lambda *a, **k: Image.new("RGB", (60, 40), "red"))
    render = call("mockup_render_source", template="t1.png",
                  source_type="queue", queue_name="akceptace.png")
    assert render.ok, render.error
    save = call("mockup_save_source_to_product", kind="single",
                folder=FOLDER, template="t1.png", source_type="queue",
                queue_name="akceptace.png")
    assert save.ok, save.error

    # 6) Delivery URL bez GUI.
    assert call("product_delivery_url_set", kind="single", folder=FOLDER,
                url="https://example.com/balicek.zip").ok

    # 7) Licenční evidence založit i ověřit jen přes MCP.
    proof = env["tmp"] / "licence.pdf"
    proof.write_bytes(b"%PDF test")
    added = call("manager_license_evidence_add",
                 product_id=env["product_id"],
                 source="Creative Fabrica", license_name="Subscription",
                 proof_path=str(proof), allowed_use="komerční prodej",
                 covered_assets=["print.png"])
    assert added.ok, added.error
    verify = call("manager_license_evidence_verify",
                  product_id=env["product_id"])
    assert verify.ok and verify.data["complete"] is True

    # 8) Žádost o schválení (rozhoduje majitel v GUI — výjimka).
    request = call("manager_request_approval",
                   approval_type="publication", entity_type="listings",
                   entity_id=1)
    assert request.ok, request.error
    pending = call("manager_pending_approvals")
    assert pending.ok and pending.data

    # 9) Draft dry-run: předkontrola bez volání Etsy, nic se nepublikuje.
    draft = call("start_etsy_draft", kind="single", folder=FOLDER,
                 dry_run=True)
    assert draft.ok, draft.error
    assert "blockers" in draft.data

    # 10) Sync dry-run (živý sync mockovaný úlohou se nespouští).
    sync = call("start_etsy_sync", dry_run=True)
    assert sync.ok, sync.error

    # 11) Analytika a týdenní report.
    assert call("manager_analytics_dashboard").ok
    report = call("manager_weekly_report", period_start="2026-12-15",
                  period_end="2026-12-22")
    assert report.ok, report.error

    # 12) Záloha a její ověření.
    backup = call("manager_backup_database")
    assert backup.ok, backup.error
    assert call("manager_backup_verify",
                backup_path=backup.data["backup_path"]).ok


def test_117_118_nove_nastroje_v_registru_a_katalogu():
    from mcp_server import access, service_layer

    new_tools = {
        "file_list": "R", "file_download": "R", "file_preview": "R",
        "file_upload_begin": "W", "file_upload_chunk": "W",
        "file_upload_commit": "W", "file_upload_abort": "W",
        "etsybrowser_system_update_status": "R",
        "etsybrowser_system_update": "X",
    }
    for name, risk in new_tools.items():
        assert access.TOOL_RISK[name] == risk
        assert name in service_layer.TOOLS
    assert "etsybrowser_system_update" in access.CONFIRM_TOOLS
    assert len(service_layer.TOOLS) == 195
