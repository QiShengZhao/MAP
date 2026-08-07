"""发布初始配置到 Nacos 配置中心（map-config）。

从 .env 读取基础配置，连同默认配置一起以 JSON 发布到 Nacos。
NACOS_ENABLED=true 时各微服务启动即从 Nacos 拉取此配置。

用法（Nacos 就绪后执行一次）：
    python scripts/init_nacos_config.py
    或 docker compose run --rm nacos-init
"""
import json
import os
import sys


def build_config() -> dict:
    """从环境变量构建配置 JSON（缺失的用默认值）。"""
    cfg = {
        # 基础设施
        "DATABASE_URL": os.getenv(
            "DATABASE_URL",
            "postgresql+asyncpg://agent_runtime:agent_runtime@postgres:5432/agent_platform"),
        "REDIS_URL": os.getenv("REDIS_URL", "redis://redis:6379/0"),
        "JWT_SECRET": os.getenv("JWT_SECRET", "change-me-in-production"),
        "OPENAI_API_KEY": os.getenv("OPENAI_API_KEY", ""),
        # 事件总线
        "EVENT_BUS": os.getenv("EVENT_BUS", "redis"),
        "KAFKA_BOOTSTRAP": os.getenv("KAFKA_BOOTSTRAP", "kafka:29092"),
        "SCHEMA_REGISTRY_URL": os.getenv("SCHEMA_REGISTRY_URL",
                                          "http://schema-registry:8081"),
        # 对象存储
        "S3_ENDPOINT": os.getenv("S3_ENDPOINT", "http://minio:9000"),
        "S3_ACCESS_KEY": os.getenv("S3_ACCESS_KEY", "minioadmin"),
        "S3_SECRET_KEY": os.getenv("S3_SECRET_KEY", "minioadmin"),
        "S3_BUCKET": os.getenv("S3_BUCKET", "agent-artifacts"),
        # 沙箱
        "SANDBOX_BACKEND": os.getenv("SANDBOX_BACKEND", "local"),
        "INTERNAL_TOKEN": os.getenv("INTERNAL_TOKEN", "internal-secret"),
        # 平台
        "PLATFORM_ADMIN_EMAILS": os.getenv("PLATFORM_ADMIN_EMAILS", ""),
        "CORS_ORIGINS": ["http://localhost:8000"],
        "PUBLIC_API_BASE": os.getenv("PUBLIC_API_BASE", ""),
    }
    return cfg


def main() -> int:
    server = os.getenv("NACOS_SERVER", "http://localhost:8848")
    namespace = os.getenv("NACOS_NAMESPACE", "")
    group = os.getenv("NACOS_GROUP", "DEFAULT_GROUP")
    data_id = os.getenv("NACOS_DATA_ID", "map-config")
    username = os.getenv("NACOS_USERNAME", "nacos")
    password = os.getenv("NACOS_PASSWORD", "nacos")

    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from app.infra.nacos_client import NacosClient

    nc = NacosClient(server=server, namespace=namespace,
                     username=username, password=password)
    content = json.dumps(build_config(), ensure_ascii=False, indent=2)
    if nc.publish_config(data_id, content, group):
        print(f"nacos config published: {data_id}@{group} "
              f"({len(build_config())} keys)")
        nc.close()
        return 0
    print(f"FAILED to publish to {server}")
    nc.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
