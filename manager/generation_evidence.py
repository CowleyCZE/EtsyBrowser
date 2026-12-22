"""Evidence přímého generování a licenční brána (bod 125).

Modul spojuje tři vrstvy, které samy o sobě nestačí:

- ``generation_runs`` / ``generation_candidates`` v SQLite nesou
  přesný model z registru bodu 124, původní i odeslaný prompt, seed,
  licenci/podmínky, odhad neuronů, kontroly motivu a výběr majitele;
- ``03_Metadata/provenance.json`` ve složce produktu je přenositelný
  doklad téhož původu včetně hashů finálních souborů;
- ``licenses_assets`` dostává automatické záznamy generated_image
  (a přes :func:`add_asset_evidence` font/upscaler/mockup), které
  kryjí cesty i SHA-256 finálních souborů.

Produkt přímého generování (``evidence_profile='direct_generation'``
nebo vazba na běh/kandidáta) bez úplného původu, výběru majitele,
kryjících hashů a AI disclosure neprojde jako publikovatelný draft
ani publikací. Legacy produkty se dál posuzují podle dosavadní
licenční evidence; explicitní draft legacy produktu bod 125 nemění.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from automation.model_registry import (
    REGISTRY_VERSION,
    estimate_neurons,
    require_allowed_model,
)
from manager import product_types, publication

AI_DISCLOSURE = (
    "This artwork was created with an AI image tool from my original "
    "prompt, then selected, composed and prepared for print by my shop."
)
PROVENANCE_SCHEMA_VERSION = 1
CHECK_KEYS = ("brand_check", "character_check", "text_check",
              "similarity_check")
CHECK_VALUES = {"pass", "fail", "unknown"}
ASSET_KINDS = {"generated_image", "font", "upscaler", "mockup", "other"}


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _clean(value) -> str:
    return str(value or "").strip()


def _require_schema(conn: sqlite3.Connection) -> None:
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    missing = {"generation_runs", "generation_candidates"} - tables
    if missing:
        raise ValueError(
            "Databáze nemá schéma bodu 125 (chybí "
            + ", ".join(sorted(missing))
            + "); nejdřív aplikuj migrace.")


def _product(conn: sqlite3.Connection, product_id: int) -> dict:
    _require_schema(conn)
    row = conn.execute(
        "SELECT * FROM products WHERE id = ?", (int(product_id),)).fetchone()
    if row is None:
        raise ValueError(f"Produkt {product_id} neexistuje.")
    return dict(row)


def _candidate(conn: sqlite3.Connection, candidate_id: int) -> dict:
    _require_schema(conn)
    row = conn.execute(
        "SELECT c.*, r.provider, r.provider_id, r.model_id, "
        "r.registry_version, r.license_name, r.license_url, "
        "r.model_card_url, r.provider_terms_url, "
        "r.provider_data_usage_url, r.terms_verified_on, "
        "r.original_prompt, r.submitted_prompt, r.negative_prompt, "
        "r.seed, r.guidance, r.steps, r.width AS requested_width, "
        "r.height AS requested_height, r.estimated_neurons, "
        "r.actual_neurons, r.status AS run_status, r.generated_at "
        "FROM generation_candidates c "
        "JOIN generation_runs r ON r.id = c.run_id WHERE c.id = ?",
        (int(candidate_id),)).fetchone()
    if row is None:
        raise ValueError(f"Kandidát generování {candidate_id} neexistuje.")
    return dict(row)


def _normalize_checks(checks) -> dict:
    if checks is None:
        checks = {}
    if not isinstance(checks, dict):
        raise TypeError("checks musí být objekt kontrol motivu.")
    unknown = sorted(set(checks) - set(CHECK_KEYS))
    if unknown:
        raise ValueError(
            "Neznámé kontroly motivu: " + ", ".join(unknown)
            + f"; povolené: {', '.join(CHECK_KEYS)}.")
    normalized = {}
    for key in CHECK_KEYS:
        value = _clean(checks.get(key) or "unknown").lower()
        if value not in CHECK_VALUES:
            raise ValueError(
                f"Kontrola {key} musí být pass/fail/unknown, ne {value!r}.")
        normalized[key] = value
    return normalized


def _validate_metadata(metadata: dict) -> dict:
    if not isinstance(metadata, dict) or not metadata:
        raise ValueError("metadata musí být doklad z Cloudflare klienta.")
    provider_id = _clean(metadata.get("provider_id"))
    model_id = _clean(metadata.get("model"))
    spec = require_allowed_model(model_id, provider=provider_id)
    expected = {
        "provider": "Cloudflare Workers AI",
        "provider_id": spec.provider,
        "model": spec.model_id,
        "license": spec.license_name,
        "license_url": spec.license_url,
        "model_card_url": spec.model_card_url,
        "provider_terms_url": spec.provider_terms_url,
        "provider_data_usage_url": spec.provider_data_usage_url,
        "registry_version": REGISTRY_VERSION,
        "registry_verified_on": spec.verified_on,
        "steps": spec.fixed_steps,
    }
    for field, value in expected.items():
        if metadata.get(field) != value:
            raise ValueError(
                f"Metadata generování nesedí s registrem modelu: "
                f"{field}={metadata.get(field)!r}, očekáváno {value!r}.")
    prompt = _clean(metadata.get("prompt"))
    if not prompt:
        raise ValueError("Metadata generování nemají přesný prompt.")
    try:
        seed = int(metadata["seed"])
        width = int(metadata["width"])
        height = int(metadata["height"])
        estimated = float(metadata["estimated_neurons"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            "Metadata generování nemají platný seed/rozměry/odhad "
            "neuronů.") from exc
    if seed < 0 or width <= 0 or height <= 0 or estimated < 0:
        raise ValueError("Metadata generování mají neplatné číselné hodnoty.")
    expected_estimate = estimate_neurons(spec, width, height)
    if abs(estimated - expected_estimate) > 0.01:
        raise ValueError(
            f"Odhad neuronů {estimated} nesedí s registrem "
            f"({expected_estimate} pro {width}x{height}).")
    guidance = metadata.get("guidance")
    if guidance is not None:
        try:
            guidance = float(guidance)
        except (TypeError, ValueError) as exc:
            raise ValueError("Guidance v metadatech není číslo.") from exc
        if guidance <= 0:
            raise ValueError("Guidance v metadatech musí být kladná.")
    generated_at = _clean(metadata.get("generated_at"))
    if not generated_at:
        raise ValueError("Metadata generování nemají generated_at.")
    image_sha = _clean(metadata.get("image_sha256")).lower()
    if len(image_sha) != 64 or any(
            char not in "0123456789abcdef" for char in image_sha):
        raise ValueError("Metadata generování nemají platný image_sha256.")
    return {
        "spec": spec,
        "prompt": prompt,
        "seed": seed,
        "width": width,
        "height": height,
        "guidance": guidance,
        "estimated_neurons": estimated,
        "generated_at": generated_at,
        "image_sha256": image_sha,
    }


def _resolve_candidate_file(candidate_path, product: dict | None) -> Path:
    folder = product.get("product_folder_path") if product else None
    resolved = publication.resolve_asset_path(candidate_path, folder)
    if resolved is None:
        raise ValueError(
            f"Soubor kandidáta neexistuje: {candidate_path}")
    return resolved


def _mark_direct(conn: sqlite3.Connection, product_id: int) -> None:
    conn.execute(
        "UPDATE products SET evidence_profile = 'direct_generation', "
        "updated_at = datetime('now') WHERE id = ?", (int(product_id),))


def record_generation_candidate(
        conn: sqlite3.Connection, *, metadata: dict, candidate_path: str,
        product_id: int | None = None, original_prompt: str | None = None,
        negative_prompt: str | None = None, checks: dict | None = None,
        actual_neurons: float | None = None,
        idempotency_key: str | None = None) -> dict:
    """Zapíše běh + kandidáta z metadat Cloudflare klienta.

    Soubor kandidáta musí existovat a jeho SHA-256, formát i rozměry
    musí sedět s metadaty. Model/licence/podmínky se porovnají
    s registrem bodu 124, takže evidenci nelze přepsat na jiný model.
    Opakovaný zápis téhož kandidáta (idempotency_key nebo stejný
    běh+hash) vrátí existující záznam.
    """
    _require_schema(conn)
    validated = _validate_metadata(metadata)
    spec = validated["spec"]
    product = _product(conn, product_id) if product_id is not None else None
    path = _resolve_candidate_file(candidate_path, product)
    actual_sha = publication.sha256_file(path)
    if actual_sha != validated["image_sha256"]:
        raise ValueError(
            "SHA-256 souboru kandidáta nesedí s metadaty generování.")
    try:
        with Image.open(path) as image:
            image.load()
            image_format = image.format
            image_width, image_height = image.size
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError("Soubor kandidáta není platný obrázek.") from exc
    if _clean(metadata.get("image_format")).upper() != image_format:
        raise ValueError("Formát kandidáta nesedí s metadaty generování.")
    if int(metadata.get("actual_width") or image_width) != image_width \
            or int(metadata.get("actual_height") or image_height) != image_height:
        raise ValueError("Rozměry kandidáta nesedí s metadaty generování.")
    if actual_neurons is not None and float(actual_neurons) < 0:
        raise ValueError("actual_neurons nesmí být záporné.")
    normalized_checks = _normalize_checks(checks)
    original = _clean(original_prompt) or validated["prompt"]
    key = _clean(idempotency_key) or None

    existing_run = None
    if key:
        row = conn.execute(
            "SELECT * FROM generation_runs WHERE idempotency_key = ?",
            (key,)).fetchone()
        if row:
            existing_run = dict(row)
            if existing_run["model_id"] != spec.model_id \
                    or existing_run["submitted_prompt"] != validated["prompt"] \
                    or int(existing_run["seed"]) != validated["seed"]:
                raise ValueError(
                    "idempotency_key už patří jinému běhu generování.")
    if existing_run is None:
        row = conn.execute(
            "SELECT r.* FROM generation_runs r "
            "JOIN generation_candidates c ON c.run_id = r.id "
            "WHERE c.sha256 = ? AND r.model_id = ? "
            "AND r.submitted_prompt = ? AND r.seed = ? LIMIT 1",
            (actual_sha, spec.model_id, validated["prompt"],
             validated["seed"])).fetchone()
        if row:
            existing_run = dict(row)

    if existing_run is None:
        cursor = conn.execute(
            "INSERT INTO generation_runs (product_id, provider, provider_id, "
            "model_id, registry_version, license_name, license_url, "
            "model_card_url, provider_terms_url, provider_data_usage_url, "
            "terms_verified_on, original_prompt, submitted_prompt, "
            "negative_prompt, seed, guidance, steps, width, height, "
            "estimated_neurons, actual_neurons, status, generated_at, "
            "idempotency_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?, ?, ?, ?, ?, 'succeeded', ?, ?)",
            (product_id, "Cloudflare Workers AI", spec.provider,
             spec.model_id, REGISTRY_VERSION, spec.license_name,
             spec.license_url, spec.model_card_url, spec.provider_terms_url,
             spec.provider_data_usage_url, spec.verified_on, original,
             validated["prompt"], _clean(negative_prompt) or None,
             validated["seed"], validated["guidance"], spec.fixed_steps,
             validated["width"], validated["height"],
             validated["estimated_neurons"],
             float(actual_neurons) if actual_neurons is not None else None,
             validated["generated_at"], key))
        run_id = int(cursor.lastrowid)
    else:
        run_id = int(existing_run["id"])
        if product_id is not None and existing_run.get("product_id") is None:
            conn.execute(
                "UPDATE generation_runs SET product_id = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (int(product_id), run_id))

    row = conn.execute(
        "SELECT * FROM generation_candidates WHERE run_id = ? AND sha256 = ?",
        (run_id, actual_sha)).fetchone()
    if row:
        candidate = dict(row)
        candidate_id = int(candidate["id"])
        if product_id is not None and candidate.get("product_id") is None:
            conn.execute(
                "UPDATE generation_candidates SET product_id = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (int(product_id), candidate_id))
    else:
        cursor = conn.execute(
            "INSERT INTO generation_candidates (run_id, product_id, "
            "file_path, sha256, image_format, width, height, size_bytes, "
            "status, checks_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, "
            "'pending', ?)",
            (run_id, product_id, str(path), actual_sha, image_format,
             image_width, image_height, path.stat().st_size,
             json.dumps(normalized_checks, ensure_ascii=False)))
        candidate_id = int(cursor.lastrowid)
    if product_id is not None:
        _mark_direct(conn, int(product_id))
    conn.commit()
    result = {"run_id": run_id, "candidate_id": candidate_id,
              "product_id": product_id, "sha256": actual_sha,
              "model": spec.model_id, "status": "pending"}
    if product_id is not None:
        result["provenance"] = export_provenance(conn, int(product_id))
    return result


def link_candidate_to_product(conn: sqlite3.Connection, candidate_id: int,
                              product_id: int) -> dict:
    """Naváže kandidáta (a jeho běh) na produkt přímého generování."""
    _product(conn, product_id)
    candidate = _candidate(conn, candidate_id)
    if candidate.get("product_id") not in (None, int(product_id)):
        raise ValueError("Kandidát už patří jinému produktu.")
    conn.execute(
        "UPDATE generation_candidates SET product_id = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (int(product_id), int(candidate_id)))
    conn.execute(
        "UPDATE generation_runs SET product_id = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (int(product_id), int(candidate["run_id"])))
    _mark_direct(conn, int(product_id))
    conn.commit()
    return {"candidate_id": int(candidate_id), "product_id": int(product_id),
            "provenance": export_provenance(conn, int(product_id))}


def set_candidate_checks(conn: sqlite3.Connection, candidate_id: int,
                         checks: dict) -> dict:
    """Zapíše kontroly značek/postav/textu/podobnosti kandidáta."""
    _candidate(conn, candidate_id)
    normalized = _normalize_checks(checks)
    conn.execute(
        "UPDATE generation_candidates SET checks_json = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (json.dumps(normalized, ensure_ascii=False), int(candidate_id)))
    conn.commit()
    candidate = _candidate(conn, candidate_id)
    if candidate.get("product_id"):
        export_provenance(conn, int(candidate["product_id"]))
    return {"candidate_id": int(candidate_id), "checks": normalized}


def set_candidate_composition(conn: sqlite3.Connection, candidate_id: int,
                              composition: dict) -> dict:
    """Zapíše kompozici/úpravy a požadované druhy assetů kandidáta.

    composition může nést např. text_used, upscaler_used,
    required_asset_kinds a popis lokálních úprav. Font/upscaler/
    mockup se pak musí doložit přes add_asset_evidence.
    """
    if not isinstance(composition, dict):
        raise TypeError("composition musí být objekt.")
    try:
        encoded = json.dumps(composition, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("composition musí být JSON serializovatelná.") from exc
    candidate = _candidate(conn, candidate_id)
    conn.execute(
        "UPDATE generation_candidates SET composition_json = ?, "
        "updated_at = datetime('now') WHERE id = ?",
        (encoded, int(candidate_id)))
    conn.commit()
    if candidate.get("product_id"):
        export_provenance(conn, int(candidate["product_id"]))
    return {"candidate_id": int(candidate_id), "composition": composition}


def select_candidate(conn: sqlite3.Connection, candidate_id: int, *,
                     note: str, edits_note: str | None = None,
                     actor: str = "owner") -> dict:
    """Výběr kandidáta majitelem; bez pass kontrol výběr neprojde."""
    if actor != "owner":
        raise PermissionError("Kandidáta může vybrat jen majitel.")
    if not _clean(note):
        raise ValueError("Výběr kandidáta vyžaduje poznámku majitele.")
    candidate = _candidate(conn, candidate_id)
    if candidate["status"] == "deleted":
        raise ValueError("Smazaného kandidáta nelze vybrat.")
    checks = _normalize_checks(json.loads(candidate["checks_json"] or "{}"))
    failed = [key for key, value in checks.items() if value != "pass"]
    if failed:
        raise PermissionError(
            "Kandidáta nelze vybrat, kontroly nejsou pass: "
            + ", ".join(failed))
    conn.execute(
        "UPDATE generation_candidates SET status = 'selected', "
        "selection_note = ?, edits_note = ?, selected_by = 'owner', "
        "selected_at = ?, updated_at = datetime('now') WHERE id = ?",
        (_clean(note), _clean(edits_note) or None, _now(),
         int(candidate_id)))
    conn.commit()
    result = {"candidate_id": int(candidate_id), "status": "selected",
              "selected_by": "owner"}
    if candidate.get("product_id"):
        result["provenance"] = export_provenance(
            conn, int(candidate["product_id"]))
    return result


def reject_candidate(conn: sqlite3.Connection, candidate_id: int, *,
                     reason: str, actor: str = "owner") -> dict:
    """Zamítnutí kandidáta majitelem s povinným důvodem."""
    if actor != "owner":
        raise PermissionError("Kandidáta může zamítnout jen majitel.")
    if not _clean(reason):
        raise ValueError("Zamítnutí kandidáta vyžaduje důvod.")
    candidate = _candidate(conn, candidate_id)
    conn.execute(
        "UPDATE generation_candidates SET status = 'rejected', "
        "selection_note = ?, selected_by = NULL, selected_at = NULL, "
        "updated_at = datetime('now') WHERE id = ?",
        (_clean(reason), int(candidate_id)))
    conn.commit()
    result = {"candidate_id": int(candidate_id), "status": "rejected"}
    if candidate.get("product_id"):
        result["provenance"] = export_provenance(
            conn, int(candidate["product_id"]))
    return result


def _provenance_path(product: dict, path: str | Path | None = None) -> Path:
    if path:
        return Path(path).expanduser()
    folder = _clean(product.get("product_folder_path"))
    if not folder:
        raise ValueError(
            "Produkt nemá složku; provenance.json nelze uložit do "
            "03_Metadata.")
    return Path(folder) / "03_Metadata" / "provenance.json"


def _selected_candidates(conn: sqlite3.Connection,
                         product_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT id FROM generation_candidates WHERE product_id = ? "
        "AND status = 'selected' ORDER BY id", (int(product_id),)).fetchall()
    return [_candidate(conn, int(row[0])) for row in rows]


def _sync_generated_image_licenses(conn: sqlite3.Connection, product: dict,
                                   proof_path: Path) -> list[int]:
    product_id = int(product["id"])
    final_details = publication.final_asset_details(
        conn, product_id, product.get("product_folder_path"))
    final_paths = [item["path"] for item in final_details]
    final_hashes = [item["sha256"] for item in final_details
                    if item["sha256"]]
    evidence_ids = []
    for candidate in _selected_candidates(conn, product_id):
        checks = _normalize_checks(
            json.loads(candidate["checks_json"] or "{}"))
        restrictions = (
            f"model={candidate['model_id']}; seed={candidate['seed']}; "
            f"prompt={candidate['submitted_prompt']}; "
            f"vygenerováno={candidate['generated_at']}; "
            f"podmínky={candidate['provider_terms_url']}; "
            f"kontroly={json.dumps(checks, ensure_ascii=False)}; "
            f"výběr majitele={candidate.get('selected_at')}")
        evidence_ids.append(product_types.add_license_evidence(
            conn, product_id,
            source="Cloudflare Workers AI",
            author=candidate["model_id"],
            license_name=(
                f"{candidate['license_name']}; model "
                f"{candidate['model_id']}"),
            proof_path=str(proof_path),
            allowed_use="prodej digitálního wall-art produktu",
            restrictions=restrictions,
            covered_assets=[candidate["file_path"], *final_paths],
            covered_sha256=[candidate["sha256"], *final_hashes],
            asset_kind="generated_image",
            license_url=candidate["license_url"],
            verified_on=candidate["terms_verified_on"],
            evidence_key=f"generation:candidate:{candidate['id']}:image",
            generation_run_id=int(candidate["run_id"]),
            generation_candidate_id=int(candidate["id"])))
    return evidence_ids


def add_asset_evidence(conn: sqlite3.Connection, product_id: int, *,
                       asset_kind: str, source: str, license_name: str,
                       proof_path: str, allowed_use: str,
                       covered_assets, covered_sha256=None,
                       author: str | None = None,
                       restrictions: str | None = None,
                       license_url: str | None = None,
                       verified_on: str | None = None) -> dict:
    """Doloží font/upscaler/mockup/jiný asset včetně hashů.

    proof_path musí existovat. Když covered_sha256 chybí, spočítá se
    z existujících covered_assets; neexistující asset evidenci
    odmítne, aby se licence nevázala na vymyšlený soubor.
    """
    product = _product(conn, product_id)
    kind = _clean(asset_kind).lower()
    if kind not in ASSET_KINDS:
        raise ValueError(
            f"asset_kind musí být jeden z {sorted(ASSET_KINDS)}.")
    proof = publication.resolve_asset_path(
        proof_path, product.get("product_folder_path"))
    if proof is None:
        raise ValueError(f"Doklad licence neexistuje: {proof_path}")
    assets = publication.parse_covered_assets(covered_assets)
    if not assets:
        raise ValueError("covered_assets musí uvádět konkrétní soubory.")
    hashes = publication.parse_covered_sha256(covered_sha256)
    if not hashes:
        for asset in assets:
            resolved = publication.resolve_asset_path(
                asset, product.get("product_folder_path"))
            if resolved is None:
                raise ValueError(
                    f"Krytý asset neexistuje, hash nelze spočítat: {asset}")
            hashes.append(publication.sha256_file(resolved))
    key_material = json.dumps({
        "product_id": int(product_id), "kind": kind, "source": source,
        "license": license_name, "proof": str(proof),
        "assets": assets,
    }, ensure_ascii=False, sort_keys=True)
    evidence_key = "asset:" + hashlib.sha256(
        key_material.encode("utf-8")).hexdigest()
    evidence_id = product_types.add_license_evidence(
        conn, int(product_id), source=source, author=author,
        license_name=license_name, proof_path=str(proof),
        allowed_use=allowed_use, restrictions=restrictions,
        covered_assets=assets, covered_sha256=hashes,
        asset_kind=kind, license_url=license_url,
        verified_on=verified_on, evidence_key=evidence_key)
    result = {"evidence_id": evidence_id, "product_id": int(product_id),
              "asset_kind": kind, "covered_sha256": hashes}
    if product.get("product_folder_path"):
        result["provenance"] = export_provenance(conn, int(product_id))
    return result


def _license_records(conn: sqlite3.Connection, product_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM licenses_assets WHERE product_id = ? ORDER BY id",
        (int(product_id),)).fetchall()
    records = []
    for row in rows:
        item = dict(row)
        item["covered_assets"] = publication.parse_covered_assets(
            item.get("covered_assets"))
        item["covered_sha256"] = publication.parse_covered_sha256(
            item.get("covered_sha256"))
        records.append(item)
    return records


def build_provenance(conn: sqlite3.Connection, product_id: int) -> dict:
    """Sestaví provenance dokument produktu z DB a aktuálních souborů."""
    product = _product(conn, product_id)
    candidate_rows = conn.execute(
        "SELECT id FROM generation_candidates WHERE product_id = ? "
        "ORDER BY id", (int(product_id),)).fetchall()
    candidates = []
    runs = {}
    for row in candidate_rows:
        candidate = _candidate(conn, int(row[0]))
        runs[int(candidate["run_id"])] = {
            "run_id": int(candidate["run_id"]),
            "provider": candidate["provider"],
            "provider_id": candidate["provider_id"],
            "model": candidate["model_id"],
            "registry_version": candidate["registry_version"],
            "license": candidate["license_name"],
            "license_url": candidate["license_url"],
            "model_card_url": candidate["model_card_url"],
            "provider_terms_url": candidate["provider_terms_url"],
            "provider_data_usage_url":
                candidate["provider_data_usage_url"],
            "terms_verified_on": candidate["terms_verified_on"],
            "original_prompt": candidate["original_prompt"],
            "submitted_prompt": candidate["submitted_prompt"],
            "negative_prompt": candidate["negative_prompt"],
            "seed": candidate["seed"],
            "guidance": candidate["guidance"],
            "steps": candidate["steps"],
            "width": candidate["requested_width"],
            "height": candidate["requested_height"],
            "estimated_neurons": candidate["estimated_neurons"],
            "actual_neurons": candidate["actual_neurons"],
            "status": candidate["run_status"],
            "generated_at": candidate["generated_at"],
        }
        candidates.append({
            "candidate_id": int(candidate["id"]),
            "run_id": int(candidate["run_id"]),
            "file_path": candidate["file_path"],
            "sha256": candidate["sha256"],
            "image_format": candidate["image_format"],
            "width": candidate["width"],
            "height": candidate["height"],
            "size_bytes": candidate["size_bytes"],
            "status": candidate["status"],
            "checks": _normalize_checks(
                json.loads(candidate["checks_json"] or "{}")),
            "selection_note": candidate["selection_note"],
            "edits_note": candidate["edits_note"],
            "selected_by": candidate["selected_by"],
            "selected_at": candidate["selected_at"],
            "composition": json.loads(
                candidate["composition_json"] or "{}"),
        })
    final_details = publication.final_asset_details(
        conn, int(product_id), product.get("product_folder_path"))
    marketing_rows = conn.execute(
        "SELECT path, file_name, size_bytes, sha256 FROM product_files "
        "WHERE product_id = ? AND file_type = 'marketing' ORDER BY path",
        (int(product_id),)).fetchall() \
        if "sha256" in {row[1] for row in conn.execute(
            "PRAGMA table_info(product_files)")} else []
    marketing = []
    for path, file_name, size_bytes, stored_sha in marketing_rows:
        resolved = publication.resolve_asset_path(
            path, product.get("product_folder_path"))
        marketing.append({
            "path": path, "file_name": file_name,
            "size_bytes": resolved.stat().st_size if resolved else size_bytes,
            "sha256": (publication.sha256_file(resolved)
                       if resolved else stored_sha),
            "exists": resolved is not None,
        })
    return {
        "schema_version": PROVENANCE_SCHEMA_VERSION,
        "exported_at": _now(),
        "product": {
            "product_id": int(product["id"]),
            "sku": product.get("sku"),
            "name": product.get("name"),
            "evidence_profile": product.get("evidence_profile"),
            "product_folder_path": product.get("product_folder_path"),
        },
        "ai_disclosure": AI_DISCLOSURE,
        "generation_runs": [runs[key] for key in sorted(runs)],
        "candidates": candidates,
        "final_files": final_details,
        "marketing_files": marketing,
        "licenses": _license_records(conn, int(product_id)),
    }


def export_provenance(conn: sqlite3.Connection, product_id: int,
                      path: str | Path | None = None) -> dict:
    """Synchronizuje automatické licence a atomicky zapíše provenance.json."""
    product = _product(conn, product_id)
    target = _provenance_path(product, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    evidence_ids = _sync_generated_image_licenses(conn, product, target)
    document = build_provenance(conn, int(product_id))
    encoded = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=".provenance-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return {"path": str(target),
            "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
            "license_evidence_ids": evidence_ids}


def _required_asset_kinds(selected: list[dict], conn: sqlite3.Connection,
                          product_id: int) -> set[str]:
    required = {"generated_image"}
    for candidate in selected:
        try:
            composition = json.loads(candidate["composition_json"] or "{}")
        except ValueError:
            composition = {}
        for kind in composition.get("required_asset_kinds") or []:
            if _clean(kind).lower() in ASSET_KINDS:
                required.add(_clean(kind).lower())
        if composition.get("text_used"):
            required.add("font")
        if composition.get("upscaler_used"):
            required.add("upscaler")
        if composition.get("mockups_used"):
            required.add("mockup")
    marketing = conn.execute(
        "SELECT 1 FROM product_files WHERE product_id = ? "
        "AND file_type = 'marketing' LIMIT 1",
        (int(product_id),)).fetchone()
    if marketing:
        required.add("mockup")
    return required


def _disclosure_ok(description) -> bool:
    normalized = " ".join(_clean(description).lower().split())
    return " ".join(AI_DISCLOSURE.lower().split()) in normalized


def generation_evidence_status(
        conn: sqlite3.Connection, product_id: int, *,
        listing_id: int | None = None,
        description: str | None = None) -> dict:
    """Úplnost původu přímého generování pro draft/publikaci.

    Legacy produkt bez vazby na generování vrací required=False a
    complete=True; jeho licenci dál posuzuje license_evidence_status.
    """
    product = _product(conn, product_id)
    required = publication.direct_generation_required(conn, int(product_id))
    license_status = publication.license_evidence_status(
        conn, int(product_id))
    if not required:
        return {"required": False, "complete": True, "blockers": [],
                "product_id": int(product_id),
                "license": license_status,
                "ai_disclosure": AI_DISCLOSURE}
    blockers: list[str] = []
    selected = _selected_candidates(conn, int(product_id))
    if not selected:
        blockers.append(
            "chybí kandidát vybraný majitelem (generation_candidates "
            "status=selected)")
    for candidate in selected:
        try:
            spec = require_allowed_model(
                candidate["model_id"], provider=candidate["provider_id"])
        except ValueError as exc:
            blockers.append(str(exc))
            continue
        if candidate["license_name"] != spec.license_name \
                or candidate["license_url"] != spec.license_url \
                or candidate["provider_terms_url"] != spec.provider_terms_url:
            blockers.append(
                f"kandidát {candidate['id']}: licence/podmínky nesedí "
                "s registrem modelu")
        if candidate["run_status"] != "succeeded":
            blockers.append(
                f"kandidát {candidate['id']}: běh generování není succeeded")
        if candidate.get("selected_by") != "owner" \
                or not candidate.get("selected_at") \
                or not _clean(candidate.get("selection_note")):
            blockers.append(
                f"kandidát {candidate['id']}: chybí evidovaný výběr majitele")
        checks = _normalize_checks(
            json.loads(candidate["checks_json"] or "{}"))
        failed = [key for key, value in checks.items() if value != "pass"]
        if failed:
            blockers.append(
                f"kandidát {candidate['id']}: kontroly nejsou pass: "
                + ", ".join(failed))
        resolved = publication.resolve_asset_path(
            candidate["file_path"], product.get("product_folder_path"))
        if resolved is None:
            blockers.append(
                f"kandidát {candidate['id']}: soubor chybí na disku: "
                f"{candidate['file_path']}")
        elif publication.sha256_file(resolved) != candidate["sha256"]:
            blockers.append(
                f"kandidát {candidate['id']}: SHA-256 souboru se liší "
                "od evidence")
    if not license_status["complete"]:
        detail = "; ".join(license_status["problems"]) or (
            "chybí: " + ", ".join(license_status["missing"]))
        blockers.append(f"licenční evidence není úplná ({detail})")
    required_kinds = _required_asset_kinds(
        selected, conn, int(product_id))
    valid_kinds = set(license_status.get("valid_asset_kinds") or [])
    missing_kinds = sorted(required_kinds - valid_kinds)
    if missing_kinds:
        blockers.append(
            "chybí platná licenční evidence assetů: "
            + ", ".join(missing_kinds))

    provenance_path = None
    provenance = None
    try:
        provenance_path = _provenance_path(product)
    except ValueError as exc:
        blockers.append(str(exc))
    if provenance_path is not None:
        if not provenance_path.is_file():
            blockers.append(
                f"chybí provenance.json: {provenance_path}")
        else:
            try:
                provenance = json.loads(
                    provenance_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                blockers.append(
                    f"provenance.json nelze přečíst: {provenance_path}")
    if isinstance(provenance, dict):
        if provenance.get("schema_version") != PROVENANCE_SCHEMA_VERSION:
            blockers.append("provenance.json má nepodporovanou verzi schématu")
        prov_product = provenance.get("product") or {}
        if prov_product.get("product_id") != int(product_id) \
                or prov_product.get("sku") != product.get("sku"):
            blockers.append("provenance.json patří jinému produktu")
        if provenance.get("ai_disclosure") != AI_DISCLOSURE:
            blockers.append("provenance.json nemá povinné AI disclosure")
        prov_candidates = {
            item.get("candidate_id"): item
            for item in provenance.get("candidates") or []
            if isinstance(item, dict)}
        for candidate in selected:
            item = prov_candidates.get(int(candidate["id"]))
            if not item or item.get("status") != "selected" \
                    or item.get("sha256") != candidate["sha256"]:
                blockers.append(
                    f"provenance.json nekryje vybraného kandidáta "
                    f"{candidate['id']}")
        prov_final_hashes = {
            item.get("sha256")
            for item in provenance.get("final_files") or []
            if isinstance(item, dict) and item.get("sha256")}
        current_final_hashes = set(license_status.get("final_hashes") or [])
        if prov_final_hashes != current_final_hashes:
            blockers.append(
                "provenance.json nekryje aktuální SHA-256 finálních "
                "souborů; exportuj ho znovu po výrobě finálních souborů")

    descriptions = []
    if description is not None:
        descriptions.append(description)
    if listing_id is not None:
        row = conn.execute(
            "SELECT description FROM listings WHERE id = ?",
            (int(listing_id),)).fetchone()
        if row:
            descriptions.append(row[0])
    elif description is None:
        descriptions.extend(
            row[0] for row in conn.execute(
                "SELECT description FROM listings WHERE product_id = ?",
                (int(product_id),)).fetchall())
    if descriptions and not any(_disclosure_ok(item) for item in descriptions):
        blockers.append(
            "popis listingu nemá povinné AI disclosure: " + AI_DISCLOSURE)
    return {
        "required": True,
        "complete": not blockers,
        "blockers": blockers,
        "product_id": int(product_id),
        "selected_candidate_ids": [int(item["id"]) for item in selected],
        "required_asset_kinds": sorted(required_kinds),
        "valid_asset_kinds": sorted(valid_kinds),
        "provenance_path": str(provenance_path) if provenance_path else None,
        "ai_disclosure": AI_DISCLOSURE,
        "license": license_status,
    }


def publishable_draft_blockers(conn: sqlite3.Connection, product_id: int, *,
                               description: str | None = None) -> list[str]:
    """Blokery publikovatelného draftu přímého generování.

    Legacy produkt vrací prázdný seznam: bod 125 nemění explicitně
    objednaný draft legacy produktu, publikace dál vyžaduje licenci.
    """
    status = generation_evidence_status(
        conn, int(product_id), description=description)
    return list(status["blockers"]) if status["required"] else []
