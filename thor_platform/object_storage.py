import aioboto3
from botocore.exceptions import ClientError
from thor_platform.config import settings

class ObjectStorage:
    def __init__(self):
        self._session = aioboto3.Session()

    def _client(self):
        return self._session.client(
            "s3", endpoint_url=settings.S3_ENDPOINT,
            aws_access_key_id=settings.S3_ACCESS_KEY,
            aws_secret_access_key=settings.S3_SECRET_KEY)

    async def ensure_bucket(self, bucket: str | None = None) -> None:
        """幂等建桶：先探测（``head_bucket``）再建。``bucket`` 缺省时用
        ``settings.S3_BUCKET``（原有单桶 artifact 用途，3A3 之前的唯一调用
        方，见 ``app/main.py`` 启动钩子）；3A3 起 ``app.infra.lake.
        ensure_buckets()`` 显式传参给三个新桶（map-raw/map-datasets/
        map-models）复用同一实现，不重复写 head/create 逻辑。"""
        target = bucket or settings.S3_BUCKET
        async with self._client() as s3:
            try:
                await s3.head_bucket(Bucket=target)
            except Exception:
                await s3.create_bucket(Bucket=target)

    async def put_bucket_lifecycle(self, bucket: str, rules: list[dict]) -> None:
        """MinIO ILM——S3 兼容的 Bucket Lifecycle Configuration API
        （``PutBucketLifecycleConfiguration``）。整份配置是覆盖式写入，调用
        方传完整规则列表；不在这里模拟"追加一条规则"的 merge 语义，S3 API
        本身没有这个语义，假装有只会在下次调用时悄悄丢掉调用方没传的规则。
        """
        async with self._client() as s3:
            await s3.put_bucket_lifecycle_configuration(
                Bucket=bucket, LifecycleConfiguration={"Rules": rules})

    @staticmethod
    def make_key(tenant_id, run_id, name):
        return f"tenants/{tenant_id}/runs/{run_id}/{name}"

    @staticmethod
    def product_image_key(name: str) -> str:
        """商品图片对象键：products/<name>（name 建议为产品 id 或 uuid+扩展名）。"""
        return f"products/{name}"

    async def get(self, key: str, bucket: str | None = None) -> bytes:
        async with self._client() as s3:
            resp = await s3.get_object(Bucket=bucket or settings.S3_BUCKET, Key=key)
            return await resp["Body"].read()

    @staticmethod
    def checkpoint_key(tenant_id: str, run_id: str, version: int) -> str:
        return f"tenants/{tenant_id}/checkpoints/{run_id}/v{version}.json"

    async def put(self, key, data, mime="application/octet-stream",
                  bucket: str | None = None):
        async with self._client() as s3:
            await s3.put_object(Bucket=bucket or settings.S3_BUCKET, Key=key,
                                Body=data, ContentType=mime)

    async def presigned_url(self, key, expires=3600):
        async with self._client() as s3:
            return await s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": settings.S3_BUCKET, "Key": key},
                ExpiresIn=expires)

    async def delete(self, key: str, bucket: str | None = None) -> None:
        """删除对象；不存在时静默忽略（S3 删除是幂等的）。"""
        async with self._client() as s3:
            await s3.delete_object(Bucket=bucket or settings.S3_BUCKET, Key=key)

    async def exists(self, key: str, *, bucket: str) -> bool:
        """Exact-object head; only a definitive S3 not-found is absence."""
        try:
            async with self._client() as s3:
                await s3.head_object(Bucket=bucket, Key=key)
            return True
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise

object_storage = ObjectStorage()
