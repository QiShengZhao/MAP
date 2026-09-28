from types import SimpleNamespace

import pytest

from MAPstore.core.object_storage import CommerceObjectStorage


class FakeS3:
    def __init__(self):
        self.calls = []

    async def get_object(self, **kwargs):
        self.calls.append(("get_object", kwargs))
        return {"Body": SimpleNamespace(read=self._read)}

    async def _read(self):
        return b"existing-object"

    async def put_object(self, **kwargs):
        self.calls.append(("put_object", kwargs))

    async def delete_object(self, **kwargs):
        self.calls.append(("delete_object", kwargs))

    async def generate_presigned_url(self, operation, **kwargs):
        self.calls.append(("presign", operation, kwargs))
        return "https://storage.example/presigned"


class ClientContext:
    def __init__(self, client):
        self.client = client

    async def __aenter__(self):
        return self.client

    async def __aexit__(self, *_):
        return None


@pytest.mark.asyncio
async def test_commerce_storage_preserves_existing_bucket_and_object_operations(monkeypatch):
    import MAPstore.core.object_storage as module

    config = SimpleNamespace(
        COMMERCE_S3_ENDPOINT="http://minio:9000",
        COMMERCE_S3_ACCESS_KEY="commerce-access",
        COMMERCE_S3_SECRET_KEY="commerce-secret",
        COMMERCE_S3_BUCKET="agent-artifacts",
    )
    fake = FakeS3()
    storage = CommerceObjectStorage(config)
    client_args = {}
    def client_factory(*args, **kwargs):
        client_args.update(service=args[0], **kwargs)
        return ClientContext(fake)
    monkeypatch.setattr(storage._session, "client", client_factory)

    assert await storage.get("products/item-1.png") == b"existing-object"
    await storage.put("products/item-1.png", b"image", "image/png")
    url = await storage.presigned_url("exports/file.csv", expires=300)
    await storage.delete("products/obsolete.png")

    assert url == "https://storage.example/presigned"
    assert [call[0] for call in fake.calls] == [
        "get_object", "put_object", "presign", "delete_object"]
    assert fake.calls[0][1] == {"Bucket": "agent-artifacts", "Key": "products/item-1.png"}
    assert fake.calls[1][1]["ContentType"] == "image/png"
    assert fake.calls[2][2]["Params"]["Bucket"] == "agent-artifacts"
    assert fake.calls[2][2]["ExpiresIn"] == 300
    assert fake.calls[3][1]["Bucket"] == "agent-artifacts"
    assert client_args == {
        "service": "s3", "endpoint_url": "http://minio:9000",
        "aws_access_key_id": "commerce-access",
        "aws_secret_access_key": "commerce-secret",
    }


def test_commerce_storage_has_no_shared_thor_object_storage_import():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "core" / "object_storage.py"
    text = source.read_text(encoding="utf-8")
    assert "thor.core" not in text
    assert "COMMERCE_S3_" in text


def test_commerce_object_storage_runtime_and_image_are_owner_local():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    dockerfile = (root / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "MAPstore/core/object_storage.py" in dockerfile
    assert "thor.core/object_storage.py" not in dockerfile
    for relative in (
        "MAPstore/services/shop_order/api.py",
        "MAPstore/services/shop_erp/api.py",
        "MAPstore/services/shop_erp/data_transfer.py",
        "MAPstore/services/shop_erp/data_transfer_api.py",
        "MAPstore/services/shop_erp/storefront_internal_api.py",
    ):
        source = (root / relative).read_text()
        assert "from MAPstore.core.object_storage import object_storage" in source
        assert "from thor.core.object_storage import object_storage" not in source
    for relative in ("docker-compose.yml", "docker-compose.shop.yml",
                     "MAPstore/deploy/k8s-shop.yaml"):
        source = (root / relative).read_text()
        for name in ("COMMERCE_S3_ACCESS_KEY", "COMMERCE_S3_SECRET_KEY",
                     "COMMERCE_S3_BUCKET"):
            assert name in source
