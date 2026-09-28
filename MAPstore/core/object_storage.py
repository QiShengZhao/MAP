"""Commerce-owned S3-compatible object storage adapter."""
from __future__ import annotations

import aioboto3

from MAPstore.core.config import settings


class CommerceObjectStorage:
    def __init__(self, config=settings):
        self._settings = config
        self._session = aioboto3.Session()

    def _client(self):
        config = self._settings
        if not config.COMMERCE_S3_ACCESS_KEY.strip():
            raise RuntimeError("COMMERCE_S3_ACCESS_KEY is required")
        if not config.COMMERCE_S3_SECRET_KEY.strip():
            raise RuntimeError("COMMERCE_S3_SECRET_KEY is required")
        if not config.COMMERCE_S3_BUCKET.strip():
            raise RuntimeError("COMMERCE_S3_BUCKET is required")
        return self._session.client(
            "s3",
            endpoint_url=config.COMMERCE_S3_ENDPOINT.strip() or None,
            aws_access_key_id=config.COMMERCE_S3_ACCESS_KEY,
            aws_secret_access_key=config.COMMERCE_S3_SECRET_KEY,
        )

    async def get(self, key: str, bucket: str | None = None) -> bytes:
        async with self._client() as s3:
            response = await s3.get_object(
                Bucket=bucket or self._settings.COMMERCE_S3_BUCKET, Key=key)
            return await response["Body"].read()

    async def put(self, key: str, data: bytes,
                  mime: str = "application/octet-stream",
                  bucket: str | None = None) -> None:
        async with self._client() as s3:
            await s3.put_object(
                Bucket=bucket or self._settings.COMMERCE_S3_BUCKET,
                Key=key, Body=data, ContentType=mime)

    async def presigned_url(self, key: str, expires: int = 3600) -> str:
        async with self._client() as s3:
            return await s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": self._settings.COMMERCE_S3_BUCKET, "Key": key},
                ExpiresIn=expires,
            )

    async def delete(self, key: str, bucket: str | None = None) -> None:
        async with self._client() as s3:
            await s3.delete_object(
                Bucket=bucket or self._settings.COMMERCE_S3_BUCKET, Key=key)


object_storage = CommerceObjectStorage()
