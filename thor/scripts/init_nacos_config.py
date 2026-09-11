"""发布初始配置到 Nacos 配置中心（thor-config）。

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
        # LLM 统一经 NewAPI 网关（租户与平台内部一律走 newapi，不直连外部 LLM）
        "NEWAPI_BASE_URL": os.getenv("NEWAPI_BASE_URL", "http://new-api:3000"),
        "NEWAPI_PUBLIC_URL": os.getenv("NEWAPI_PUBLIC_URL",
                                        "https://newapi.metaflowing.com"),
        "NEWAPI_ADMIN_USERNAME": os.getenv("NEWAPI_ADMIN_USERNAME", "root"),
        "NEWAPI_ADMIN_PASSWORD": os.getenv("NEWAPI_ADMIN_PASSWORD", ""),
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
    # 平台模型路由 provider：优先发布指向 NewAPI 网关的 provider
    # （NEWAPI_PROVIDER_KEY 为网关令牌；未提供则留空，运行时走兜底/手动配置）
    newapi_base = os.getenv("NEWAPI_BASE_URL", "http://new-api:3000")
    provider_key = os.getenv("NEWAPI_PROVIDER_KEY", "").strip()
    providers = []
    if provider_key:
        providers.append({
            "name": "newapi", "type": "openai", "api_key": provider_key,
            "base_url": newapi_base,
            "models": ["deepseek-chat", "gpt-4o-mini"],
            "priority": 1, "weight": 10, "timeout": 120.0,
        })
    cfg["MODEL_PROVIDERS_JSON"] = json.dumps(providers, ensure_ascii=False)
    return cfg


def main() -> int:
    server = os.getenv("NACOS_SERVER", "http://localhost:8848")
    namespace = os.getenv("NACOS_NAMESPACE", "")
    group = os.getenv("NACOS_GROUP", "DEFAULT_GROUP")
    data_id = os.getenv("NACOS_DATA_ID", "thor-config")
    username = os.getenv("NACOS_USERNAME", "nacos")
    password = os.getenv("NACOS_PASSWORD", "nacos")

    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from thor_platform.nacos_client import NacosClient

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
