"""Catalog's social-share detector is Commerce-owned and keeps its UA contract."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_social_crawler_detection_is_catalog_owned():
    from MAPstore.services.shop_catalog.social_crawler import detect_social_crawler

    assert detect_social_crawler(None) is None
    assert detect_social_crawler("Mozilla/5.0") is None
    assert detect_social_crawler("Mozilla/5.0 Twitterbot/1.0") == "Twitterbot"
    assert detect_social_crawler("MicroMessenger WhatsApp") == "MicroMessenger"


def test_catalog_image_does_not_copy_thor_social_crawler():
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "thor/platform/infra/social_crawler.py" not in dockerfile
    assert "COPY MAPstore/services/shop_catalog MAPstore/services/shop_catalog" in dockerfile
    source = (ROOT / "MAPstore/services/shop_catalog/seo.py").read_text()
    assert "from MAPstore.services.shop_catalog.social_crawler import" in source
    assert "from thor.platform.infra.social_crawler import" not in source
