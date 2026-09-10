"""Static release contract for ecommerce carrier configuration scope."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _service_block(text: str, start: str, end: str) -> str:
    return text.split(start, 1)[1].split(end, 1)[0]


def test_compose_scopes_yunexpress_booking_and_tracking_credentials():
    text = (ROOT / "docker-compose.yml").read_text()
    order = _service_block(text, "  shop-order:\n", "  shop-support:\n")
    erp = _service_block(text, "  shop-erp:\n", "  agent:\n")
    for key in (
        "YUNEXPRESS_APP_ID", "YUNEXPRESS_APP_SECRET",
        "YUNEXPRESS_SOURCE_KEY", "YUNEXPRESS_API_BASE",
        "LOGISTICS_POLL_MINUTES",
    ):
        assert key in order
        assert key in erp


def test_production_k8s_uses_service_specific_logistics_secrets():
    text = (ROOT / "backend/deploy/k8s-shop.yaml").read_text()
    order = _service_block(
        text, "metadata: { name: shop-order, namespace:",
        "metadata: { name: shop-order, namespace: agent-platform }\nspec:\n  selector:")
    erp = text.split(
        "metadata: { name: shop-erp, namespace: agent-platform }", 1)[1]
    for block, secret_name in ((order, "shop-order-env"),
                               (erp, "shop-erp-env")):
        for key in (
            "YUNEXPRESS_APP_ID", "YUNEXPRESS_APP_SECRET",
            "YUNEXPRESS_SOURCE_KEY", "YUNEXPRESS_API_BASE",
        ):
            assert f"name: {key}" in block
            assert f"name: {secret_name}, key: {key}" in block
        assert "name: LOGISTICS_POLL_MINUTES" in block

