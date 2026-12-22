"""product_create: založení produktu ve skladu přes MCP."""
import json


from gui import products
from mcp_server import service_layer


def test_product_create_dry_run_a_zalozeni(tmp_path, monkeypatch):
    singles = tmp_path / "Singles"; singles.mkdir()
    monkeypatch.setattr(products, "KINDS",
                        {"single": ("Single", singles),
                         "bundle": ("Bundle", tmp_path / "Bundles")})
    monkeypatch.setattr(products.core, "SINGLES_DIR", singles)
    monkeypatch.setattr(products.core, "BUNDLES_DIR", tmp_path / "Bundles")
    monkeypatch.setattr(products, "_KINDS_SYNCED",
                        (singles, tmp_path / "Bundles"))
    args = {"kind": "single", "sku": "SP-261222-01-S",
            "slug": "WinterPoster", "title": "Winter Poster",
            "tags": ["christmas wall art"], "price": 7.9}
    dry = service_layer.call_tool("product_create", {**args, "dry_run": True})
    assert dry.ok and dry.data["ready"] is True
    assert not (singles / "SP-261222-01-S_WinterPoster").exists()
    live = service_layer.call_tool("product_create", args)
    assert live.ok and live.data["created"] is True
    meta = json.loads((singles / "SP-261222-01-S_WinterPoster" /
                       "03_Metadata" / "listing_data.json").read_text())
    assert meta["sku"] == "SP-261222-01-S"
    assert meta["pricing"] == {"currency": "EUR", "amount": 7.9}
    again = service_layer.call_tool("product_create", args)
    assert again.ok is False
