from pathlib import Path


ADMIN_HTML = (Path(__file__).resolve().parents[1] / "app" / "static"
              / "admin" / "index.html")


def test_admin_console_has_no_shop_navigation_or_views():
    source = ADMIN_HTML.read_text()
    for view in ("products", "purchaseorders", "shoporders", "aftersale",
                 "support", "coupons"):
        assert f'data-view="{view}"' not in source
        assert f'id="view-{view}"' not in source
