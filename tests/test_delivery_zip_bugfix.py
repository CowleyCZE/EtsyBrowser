"""Regrese: delivery ZIP nesmí rozbít licenční bránu (Galentine's).

build_delivery_zips dřív mazal všechny ZIPy v 04_Delivery včetně
candidate ZIPu krytého evidencí a licenční brána pak fail-closed
odmítla draft direct-gen single produktu.
"""

from manager import db, publication


def test_build_delivery_zips_nemaze_cizi_zip(tmp_path):
    from automation import super_robot as sr

    product = tmp_path / "SP-1_GalentinesSign"
    print_dir = product / "01_Print_Files"
    print_dir.mkdir(parents=True)
    (print_dir / "poster.jpg").write_bytes(b"jpg-data")
    delivery = product / "04_Delivery"
    delivery.mkdir()
    candidate = delivery / "SP-1-candidate-59_Print_Files.zip"
    candidate.write_bytes(b"candidate")
    old_own = delivery / "SP-1_Print_Files.zip"
    old_own.write_bytes(b"stary")

    result = sr.build_delivery_zips(str(product), "SP-1")

    assert result is not None and len(result) == 1
    assert candidate.exists(), "candidate ZIP krytý evidencí musí zůstat"
    assert old_own.exists() and old_own.read_bytes() != b"stary"


def test_delivery_zip_neni_finalni_asset(tmp_path):
    db_path = tmp_path / "manager.db"
    db.migrate(db_path)
    conn = db.connect(db_path)
    try:
        product_id = conn.execute(
            "INSERT INTO products (sku, product_folder_path) "
            "VALUES ('SP-1', ?)", (str(tmp_path),)).lastrowid
        for path in ("01_Print_Files/poster.jpg",
                     "04_Delivery/SP-1_Print_Files.zip",
                     "04_Delivery/SP-1-candidate-59_Print_Files.zip"):
            conn.execute(
                "INSERT INTO product_files (product_id, file_name, path, "
                "is_final) VALUES (?, ?, ?, 1)",
                (product_id, path.rsplit("/", 1)[-1], path))
        conn.commit()
        details = publication.final_asset_details(conn, product_id,
                                                 str(tmp_path))
        assert [d["path"] for d in details] == ["01_Print_Files/poster.jpg"]
        assert publication._final_assets(conn, product_id) == [
            "01_Print_Files/poster.jpg"]
    finally:
        conn.close()
