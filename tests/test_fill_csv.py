"""Testy fill_csv.py a generate_sku (bez sítě, vše v tmp adresáři)."""

import csv
import re

import pytest

from src.fill_csv import generate_etsy_csv, read_products_csv, validate_products_csv


def _write_csv(path, rows, fieldnames=None):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames or ["title", "description", "price", "tags", "image_paths"])
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def test_read_products_csv(tmp_path):
    p = tmp_path / "products.csv"
    _write_csv(p, [{"title": "A", "description": "d", "price": "5.90", "tags": "x", "image_paths": "a.png"}])
    products = read_products_csv(str(p))
    assert len(products) == 1 and products[0]["title"] == "A"


def test_read_products_csv_missing_file():
    with pytest.raises(FileNotFoundError):
        read_products_csv("neexistuje.csv")


def test_generate_etsy_csv_columns_and_defaults(tmp_path):
    out = tmp_path / "etsy.csv"
    products = [{"title": "T", "description": "D", "price": "5,90", "image_paths": "a.png;b.png"}]
    result = generate_etsy_csv(products, str(out))
    assert result == str(out)

    with open(out, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    row = rows[0]
    assert row["shop_section_id"] == ""          # Etsy očekává shop_section_id
    assert row["quantity"] == "999"
    assert row["is_digital"] == "true"
    assert row["image_urls"] == "a.png\nb.png"  # středníky → nové řádky


def test_validate_products_csv(tmp_path):
    ok = tmp_path / "ok.csv"
    _write_csv(ok, [{"title": "A", "description": "d", "price": "1", "tags": "", "image_paths": ""}])
    assert validate_products_csv(str(ok)) is True

    bad_header = tmp_path / "bad.csv"
    _write_csv(bad_header, [{"title": "A", "description": "d", "price": "1"}], fieldnames=["title", "description", "price"])
    assert validate_products_csv(str(bad_header)) is True

    missing = tmp_path / "missing.csv"
    with open(missing, "w", encoding="utf-8", newline="") as f:
        csv.DictWriter(f, fieldnames=["title", "description"]).writeheader()
    assert validate_products_csv(str(missing)) is False

    empty = tmp_path / "empty.csv"
    _write_csv(empty, [])
    assert validate_products_csv(str(empty)) is False


def test_generate_sku_format_and_sequence(tmp_path, monkeypatch):
    import automation.super_robot as sr

    monkeypatch.setattr(sr, "SKU_REGISTRY_PATH", tmp_path / "sku_registry.json")
    monkeypatch.setattr(sr, "SINGLES_DIR", tmp_path / "singles")
    monkeypatch.setattr(sr, "BUNDLES_DIR", tmp_path / "bundles")

    sku1 = sr.generate_sku("S")
    sku2 = sr.generate_sku("S")
    sku3 = sr.generate_sku("B")

    assert re.fullmatch(r"SP-\d{6}-\d{2}-S", sku1)
    assert sku2.endswith("-02-S") and sku1.endswith("-01-S")
    assert sku3.endswith("-01-B")  # samostatný pořadí pro Bundle

    # Perzistence: nový běh pokračuje v pořadí (nezávislé na složkách)
    sku4 = sr.generate_sku("S")
    assert sku4.endswith("-03-S")
