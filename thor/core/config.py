import json
import logging
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource
from pydantic_settings.sources import EnvSettingsSource

log = logging.getLogger("config")


class _CorsAllowlistEnvSource(EnvSettingsSource):
    """Leave CORS allowlists for the Settings validator to decode.

    Pydantic Settings otherwise JSON-decodes list fields before field
    validators run.  Compose can emit an explicit bracketed allowlist without
    JSON quotes, so only this field needs to reach the validator unchanged.
    """

    def decode_complex_value(self, field_name, field, value):
        if field_name == "CORS_ORIGINS":
            return value
        return super().decode_complex_value(field_name, field, value)


class Settings(BaseSettings):
    ENV: str = "dev"                       # dev | test | staging | production
    # Split services share this Settings model but must not receive unrelated
    # platform/Agent secrets merely to enable production hardening.  Compose
    # and Kubernetes set an explicit role for every commerce microservice;
    # the empty default preserves the full platform validation contract.
    SERVICE_ROLE: str = ""

    # ---- Nacos（配置中心 + 注册中心）----
    NACOS_ENABLED: bool = False            # 开关：置 true 才连 Nacos
    NACOS_SERVER: str = "http://nacos:8848"
    NACOS_NAMESPACE: str = ""              # 默认 public
    NACOS_GROUP: str = "DEFAULT_GROUP"
    NACOS_DATA_ID: str = "thor-config"      # 配置中心 dataId（JSON 格式）
    NACOS_USERNAME: str = "nacos"
    NACOS_PASSWORD: str = "nacos"
    # 注册中心服务名；留空则按部署环境推导（api/agent/shop-catalog/...）
    NACOS_SERVICE_NAME: str = ""
    NACOS_IP: str = ""                     # 注册用 IP，空=自动探测

    # 基础设施
    DATABASE_URL: str = (
        "postgresql+asyncpg://agent_runtime:agent_runtime"
        "@localhost:5432/agent_platform"
    )
    # 垂直分库：留空即回落到 DATABASE_URL（物理上仍是一个库，行为不变），
    # 逐个指向独立实例即可分批切库。表归属见 app/infra/db_bindings.py。
    CATALOG_DATABASE_URL: str = ""
    AGENT_CONTROL_DATABASE_URL: str = ""
    ORDER_DATABASE_URL: str = ""
    SUPPORT_DATABASE_URL: str = ""
    ERP_DATABASE_URL: str = ""
    # Development/test compatibility is opt-in.  A process receives only its
    # own domain credential; db.url_of() rejects any unconfigured foreign
    # domain at the moment code attempts to open it.
    DB_ALLOW_SHARED_FALLBACK: bool = False
    REDIS_URL: str = "redis://localhost:6379/0"

    # JWT（兼容旧字段 + kid 轮换）
    JWT_SECRET: str = "dev-secret"
    JWT_EXPIRE_MINUTES: int = 720
    JWT_KEYS: dict[str, str] = {}
    JWT_ACTIVE_KID: str = "default"
    JWT_ACCESS_TTL_SECONDS: int = 900
    JWT_REFRESH_TTL_SECONDS: int = 86400 * 14

    # 网络安全
    CORS_ORIGINS: list[str] = [
        "http://localhost:8000", "http://127.0.0.1:8000",
        # Vite 开发服务器：client=5173 / console=5174（直连后端时需要；走 proxy 则无所谓）
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:5174", "http://127.0.0.1:5174",
    ]
    TRUSTED_HOSTS: list[str] = ["*"]
    # Capability-token storefront previews may be embedded only by this
    # explicit CSP ancestor allowlist.  Same-origin proxy deployments work
    # without configuration; a separately hosted ERP editor must opt in.
    STOREFRONT_PREVIEW_FRAME_ANCESTORS: list[str] = ["'self'"]
    # 双端运行时配置：前端 API 基址（空=同源）；桌面客户端/独立域名部署时指向 API 网关
    PUBLIC_API_BASE: str = ""
    # OAuth 社交登录（海外用户注册）：PUBLIC_BASE_URL 用于拼回调与前端跳转地址
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    # SEO 结构化数据：Organization.sameAs 社交链接（JSON 数组，留空则不输出 sameAs）
    SEO_SOCIAL_LINKS: list[str] = []
    # AI 爬虫监控埋点：GA4 Measurement Protocol 上报（服务端，爬虫不执行 JS）。
    # 两者均配置才上报；留空则仅记录访问日志 + 响应头，不发 GA 事件。
    GA_MEASUREMENT_ID: str = ""                  # 如 G-XXXXXXXXXX
    GA_API_SECRET: str = ""                      # GA4 Data Stream API secret（MP 上报用）
    GITHUB_CLIENT_ID: str = ""
    GITHUB_CLIENT_SECRET: str = ""
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    # 邮箱验证码（真实邮箱校验）：SMTP 发信；未配置且非生产环境时降级为日志输出
    SMTP_HOST: str = ""
    SMTP_PORT: int = 465
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""                       # 空则用 SMTP_USER
    # Notification adapters read provider credentials either from these
    # explicitly scoped settings or from an encrypted NotificationProvider
    # secret reference; raw message payloads never carry access tokens.
    LINE_CHANNEL_ACCESS_TOKEN: str = ""
    WHATSAPP_ACCESS_TOKEN: str = ""
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_API_VERSION: str = "v20.0"
    EMAIL_CODE_TTL_SECONDS: int = 600
    REQUIRE_EMAIL_CODE: bool = True           # 注册必须邮箱验证码（测试环境可关）
    # 短信验证码：unisms（合一短信，国内主用）/ twilio（海外备选）
    # 均未配置时手机号发码返回 503；非生产环境降级为日志输出
    SMS_PROVIDER: str = ""                    # 留空时按已配置的凭证自动选择
    UNISMS_ACCESS_KEY_ID: str = ""
    UNISMS_SIGNATURE: str = ""                # 短信签名（已审核通过的签名文本）
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_FROM: str = ""                     # 发送号码，如 +15551234567
    MAX_BODY_BYTES: int = 2 * 1024 * 1024
    RATE_LIMIT_DEFAULT: str = "120/minute"
    RATE_LIMIT_AUTH: str = "10/minute"
    SECURE_COOKIES: bool = False
    # Webhook subscriptions remain HTTPS-only unless a test/development
    # process explicitly opts into local HTTP endpoints.
    WEBHOOK_ALLOW_LOCAL_HTTP: bool = False

    # 模型
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    MODEL_PROVIDERS_JSON: str = "[]"
    MODEL_ALIASES_JSON: str = '{"default":"gpt-4o"}'
    MODEL_PRICING_JSON: str = "{}"
    # 3E3-2: opt-in registry resolution.  Legacy JSON remains the safe
    # fallback until a tenant/environment explicitly enables the gray path.
    MODEL_REGISTRY_ENABLED: bool = False
    MODEL_REGISTRY_TENANT_ID: str = ""
    MODEL_REGISTRY_ENV: str = ""
    # Opt-in governed provider weights.  When enabled, policy-authority
    # failures are fail-closed rather than silently bypassing an approved
    # rollout.  Routes without an active policy retain baseline ordering.
    MODEL_ROUTE_POLICY_ENABLED: bool = False

    # ---- ERP 智能运营（Agent 化）----
    # 灰度开关：false 时全部 agent 调用点降级为规则/默认值，核心业务不受影响
    ERP_AI_ENABLED: bool = True
    # 智能运营默认模型（走 LLM 网关 / new-api，OpenAI 兼容协议）
    ERP_AI_MODEL: str = ""
    ERP_AI_TIMEOUT: float = 30.0
    # L-D generated-code lane: fail closed by default.  Enabling it requires
    # an explicit sim/tenant allowlist; production rollout is a separate
    # governed decision and cannot be enabled accidentally by a missing env.
    RSI_LD_ENABLED: bool = False
    RSI_LD_TENANT_ALLOWLIST: list[str] = []
    # RSI pacing policy is a platform authority; operations UI reads these
    # values and the persisted deployment count from the backend quota API.
    RSI_WEEKLY_CAP: int = 10
    RSI_SIM_WEEKLY_CAP: int = 100
    RSI_INTERVAL_FACTOR: float = 2.0
    # 统计接口 Redis 缓存 TTL（秒）；0 = 关闭。高并发下避免每次重算聚合
    ERP_STATS_CACHE_TTL: int = 0
    ROUTE_STRATEGY: str = "cost"
    ROUTE_COST_LATENCY_WEIGHT: float = 0.3
    ROUTE_EXPLORATION_RATE: float = 0.05
    # ContextStrategy 的默认总预算；Runner 可由调用方显式注入窄通路策略。
    # 0 keeps the legacy Runner's uncapped memory prompt as the default;
    # operators or injected strategies may opt into an explicit budget.
    CONTEXT_MAX_TOKENS: int = 0

    # ---- Agent 控制面 → 执行层桥接 ----
    # Agent 运行环境（控制面 capability 发现用）。sim=沙箱/预发，prod=生产。
    # resolve_tool_registry 按此值从 AGENT_CONTROL 库筛选 active capabilities。
    THOR_AGENT_ENV: str = "sim"
    # 灰度开关：false 时 ConnectorRuntime 使用 AllowAllPolicyChecker（assert_binding_allowed
    # 纯函数仍强制 tenant/env/app/scope/expiry/revocation 校验）；true 时切换到
    # AccessPolicyRuntimeChecker，按 AccessPolicy 行做 per-call allow/deny/approval 评估。
    # 切换前需为每个 application 注册至少一条 effect=allow 的 AccessPolicy。
    THOR_CONTROL_PLANE_POLICY_ENABLED: bool = False
    # 密钥解析器：env=环境变量（EnvSecretResolver），file=文件系统（FileSecretResolver，
    # Docker/K8s secrets 标准模式，每个密钥一个文件）。
    THOR_SECRET_RESOLVER_TYPE: str = "env"
    THOR_SECRET_FILE_DIR: str = "/run/secrets"

    # New-API 模型网关：大模型接入 + 按令牌计费，管理端 iframe 嵌入后台
    NEWAPI_BASE_URL: str = ""               # 容器内地址，如 http://new-api:3000
    NEWAPI_PUBLIC_URL: str = ""             # 公网地址（管理端 iframe 嵌入），如 https://newapi.metaflowing.com
    NEWAPI_ADMIN_USERNAME: str = "root"
    NEWAPI_ADMIN_PASSWORD: str = ""         # 初始向导创建的管理员密码
    NEWAPI_SYNC_MINUTES: int = 5            # 用量同步周期
    DEFAULT_MONTHLY_TOKEN_QUOTA: int = 0    # 0=不限量；新租户默认月 token 配额

    # ---- 商家提现支付通道（联调用，默认沙箱桩，不真实出金）----
    # provider: stub(桩/不真实打款) | stripe | wise | paypal | off(等同 stub)
    # sandbox=True 时一律走桩（最安全，CI/本机默认）；False 且 provider 为真实通道才出金
    PAYOUT_PROVIDER: str = "stub"
    PAYOUT_SANDBOX: bool = True
    PAYOUT_STUB_LATENCY: float = 0.0        # 桩模拟网络耗时（秒）
    PAYOUT_MAX_RETRIES: int = 2             # 打款瞬时失败重试次数（指数退避）
    PAYOUT_RETRY_BACKOFF: float = 0.5       # 重试退避基数（秒）
    STRIPE_SECRET_KEY: str = ""
    PAYOUT_STRIPE_WEBHOOK_SECRET: str = ""  # Stripe Connect payout endpoint secret
    WISE_API_TOKEN: str = ""
    PAYOUT_WISE_WEBHOOK_SECRET: str = ""  # Wise callback HMAC secret
    PAYPAL_CLIENT_ID: str = ""
    PAYPAL_SECRET: str = ""

    # ---- 供货源与销售平台连接器（ERP 多渠道打通）----
    # 1688 / Alibaba 供货源（拉取 offer → AI 选品入库）。凭据齐全才触发真实抓取；
    # fixture 仅允许显式 test/dev 模式，生产缺凭据必须返回未配置并 fail closed。
    SUPPLY_1688_APP_KEY: str = ""
    SUPPLY_1688_API_SECRET: str = ""
    SUPPLY_1688_ACCESS_TOKEN: str = ""   # 用户级授权 token（拉取授权/私有商品）
    SUPPLY_1688_GATEWAY: str = "https://gw.open.1688.com/openapi"

    # 外部销售平台（Amazon / Temu / TikTok Shop）。各自凭据齐全才发真实请求，
    # 否则 ExternalMarketplaceConnector 返回「未配置」失败，不触网、不出单。
    AMAZON_SP_API_REGION: str = "na"     # na | eu | fe
    AMAZON_CLIENT_ID: str = ""
    AMAZON_CLIENT_SECRET: str = ""
    AMAZON_REFRESH_TOKEN: str = ""
    AMAZON_MARKETPLACE_ID: str = ""

    TEMU_APP_KEY: str = ""
    TEMU_APP_SECRET: str = ""
    TEMU_ACCESS_TOKEN: str = ""

    TIKTOK_SHOP_APP_KEY: str = ""
    TIKTOK_SHOP_APP_SECRET: str = ""
    TIKTOK_SHOP_ACCESS_TOKEN: str = ""
    TIKTOK_SHOP_SHOP_ID: str = ""

    # 对象存储
    S3_ENDPOINT: str = "http://localhost:9000"
    S3_ACCESS_KEY: str = "minioadmin"
    S3_SECRET_KEY: str = "minioadmin"
    S3_BUCKET: str = "agent-artifacts"

    # 沙箱
    SANDBOX_BACKEND: str = "local"         # local | docker | k8s
    DOCKER_HOST: str = ""
    SANDBOX_IMAGE: str = "agent-sandbox:latest"
    SANDBOX_TTL_SECONDS: int = 1800
    SANDBOX_CPU_CORES: float = 1.0
    SANDBOX_DISK_MB: int = 512
    SANDBOX_DOCKER_ALLOW_NET: bool = False
    BROWSER_IMAGE: str = "agent-browser:latest"
    ARTIFACT_SIDECAR_IMAGE: str = "agent-sidecar:latest"
    SANDBOX_RUNTIME_CLASS: str = "gvisor"
    SANDBOX_RUNTIME_FALLBACK: bool = True
    SANDBOX_LOCAL_BASE_DIR: str = "/tmp/agent-sandbox"
    SANDBOX_LOCAL_NO_NET: bool = False
    SANDBOX_CPU_SECONDS: int = 60
    SANDBOX_MEM_MB: int = 1024
    SANDBOX_MAX_FILE_MB: int = 100
    KUBE_IN_CLUSTER: bool = False
    INTERNAL_API_URL: str = "http://api:8000"
    INTERNAL_TOKEN: str = Field(default="", repr=False)
    THOR_COMMERCE_SERVICE_TOKEN: str = Field(default="", repr=False)
    THOR_COMMERCE_SERVICE_IDENTITY: str = ""
    COMMERCE_THOR_CONNECTOR_TOKEN: str = Field(default="", repr=False)
    COMMERCE_THOR_ANALYTICS_TOKEN: str = Field(default="", repr=False)
    COMMERCE_THOR_MODEL_TOKEN: str = Field(default="", repr=False)
    THOR_SIGNAL_CONNECTORS_ENABLED: bool = False
    # 微服务部署时的跨服务寻址（留空 = 单体/同库直查，见 infra/service_client.py）
    PLATFORM_SERVICE_URL: str = ""
    CATALOG_SERVICE_URL: str = ""
    ORDER_SERVICE_URL: str = ""
    SUPPORT_SERVICE_URL: str = ""
    ERP_SERVICE_URL: str = ""
    AGENT_SERVICE_URL: str = ""

    # Kafka / Schema Registry
    KAFKA_BOOTSTRAP: str = "kafka:9092"
    KAFKA_RF: int = 1
    KAFKA_SECURITY_PROTOCOL: str = "PLAINTEXT"
    KAFKA_SASL_MECHANISM: str = "SCRAM-SHA-512"
    KAFKA_SASL_USERNAME: str = ""
    KAFKA_SASL_PASSWORD: str = ""
    KAFKA_SSL_CAFILE: str = ""
    KAFKA_TOPIC_RUN_EVENTS: str = "run-events"
    KAFKA_TOPIC_RUN_QUEUE: str = "run-queue"
    KAFKA_TOPIC_USAGE: str = "usage-records"
    KAFKA_TOPIC_DLQ: str = "run-events.dlq"
    DLQ_MAX_RETRIES: int = 3
    EVENT_BUS: str = "redis"                  # kafka | redis
    SCHEMA_REGISTRY_URL: str = "http://schema-registry:8081"
    SCHEMA_REGISTRY_USER: str = ""
    SCHEMA_REGISTRY_PASSWORD: str = ""
    EVENT_SERIALIZATION: str = "json"         # avro | json
    RELAY_MIRROR_JSON: bool = False           # avro 模式下镜像 JSON 到 run-events-json（Flink）
    SCHEMA_COMPAT_MODE: str = "BACKWARD"

    # Stripe
    STRIPE_API_KEY: str = ""
    STRIPE_WEBHOOK_SECRET: str = ""
    STRIPE_PRICE_PRO_BASE: str = ""
    STRIPE_PRICE_TOKENS_TIERED: str = ""
    STRIPE_PRICE_SANDBOX_TIERED: str = ""

    # Waffo Pancake 跨境支付（RSA-SHA256 请求签名；webhook 用平台公钥验签）
    WAFFO_API_BASE: str = "https://api.waffo.ai"
    WAFFO_MERCHANT_ID: str = ""
    WAFFO_MERCHANT_PRIVATE_KEY: str = ""      # 商户私钥（签 API 请求）
    WAFFO_PUBLIC_KEY: str = ""                # Webhook 验签公钥（Dashboard 复制）
    WAFFO_STORE_ID: str = ""                  # 店铺 ID（STO_xxx）
    WAFFO_PRODUCT_PRO_MONTH: str = ""         # 专业版月订阅商品 ID（PROD_xxx）
    WAFFO_PRODUCT_TEAM_MONTH: str = ""        # 团队版月订阅商品 ID（PROD_xxx）
    WAFFO_CURRENCY: str = "USD"               # CNY 暂不支持作商品定价币种
    WAFFO_WEBHOOK_TOLERANCE_MS: int = 300_000  # 验签时间戳容差（5 分钟）

    # 17TRACK 跨境物流轨迹（免费版 100 单/月实时查询；未配 key 时轨迹功能降级）
    TRACK17_API_KEY: str = ""
    TRACK17_API_BASE: str = "https://api.17track.net/track/v2.2"
    TRACK17_POLL_MINUTES: int = 30
    LOGISTICS_POLL_MINUTES: int = 30
    # 跨境承运商下单凭据注入 ERP；YunExpress 同一账户也注入 Order 供其
    # owner-side 轨迹轮询。carrier.config 只能保存目的国/服务产品等非敏感
    # 路由字段，绝不能保存 app secret 或 API key。
    FOURPX_APP_KEY: str = ""
    FOURPX_APP_SECRET: str = ""
    FOURPX_API_BASE: str = "https://open.au.4px.com/router/api/service"
    YUNEXPRESS_APP_ID: str = ""
    YUNEXPRESS_APP_SECRET: str = ""
    YUNEXPRESS_SOURCE_KEY: str = ""
    YUNEXPRESS_API_BASE: str = "https://openapi-sbx.yunexpress.cn"
    ERP_SUPPLIER_WEBHOOK_SECRET: str = ""

    # 二期批次 A · N4：轨迹归档（L-E 数据管道）。默认开——这条管道的价值全在
    # 「从今天起就有数据」，默认关等于把它变成一个没人记得打开的开关。
    TRAJECTORY_ARCHIVE_ENABLED: bool = True
    TRAJECTORY_ARCHIVE_MINUTES: int = 10

    # 跨境商城 Stripe 收款（Waffo 税类白名单不含实体商品，实体商品走 Stripe）
    STRIPE_SHOP_KEY: str = ""                 # sk_test_ / sk_live_
    STRIPE_SHOP_WEBHOOK_SECRET: str = ""      # whsec_；轮换窗口可逗号分隔新旧值
    SHOP_LOW_STOCK_THRESHOLD: int = 5         # 库存穿越该阈值时邮件预警
    # 未支付结算在此时间后进入营销弃购事件；只触发 consent-aware dry-run Flow。
    SHOP_ABANDONED_CHECKOUT_MINUTES: int = 60
    SHOP_ABANDONED_CHECKOUT_POLL_SECONDS: int = 300
    STRIPE_PRICE_BASE_MONTH: str = ""
    STRIPE_PRICE_BASE_YEAR: str = ""
    STRIPE_PRICE_SEAT_MONTH: str = ""
    STRIPE_PRICE_SEAT_YEAR: str = ""
    STRIPE_AUTOMATIC_TAX: bool = False
    STRIPE_SUPPORTED_CURRENCIES: str = "usd,eur,cny"
    STRIPE_DEFAULT_CURRENCY: str = "usd"
    BILLING_TRIAL_DAYS: int = 14
    BILLING_PUBLIC_URL: str = "http://localhost:8000"
    # 商城独立站门面（如 https://shop.metaflowing.com）；为空则回跳客户端订单页
    SHOP_PUBLIC_URL: str = ""
    SEATS_INCLUDED_IN_BASE: int = 3

    PLATFORM_DAILY_BUDGET_USD: float = 10000.0
    RISK_DEFAULT_WEBHOOK: str = ""
    RISK_WEBHOOK_SECRET: str = "dev-webhook-secret"
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""
    # OTLP 附加头（如 Axiom：Authorization=Bearer <token>），格式 k1=v1,k2=v2
    OTEL_EXPORTER_HEADERS: str = ""
    MAX_AGENT_TURNS: int = 25
    # 二期引擎接入开关：默认关闭 = 与现状字节级一致。开启后，一个 Run 正常
    # 完成（无 pending tool_calls）时，额外做一次不影响真实响应的影子评估
    # （用新 ReAct 引擎独立回放同一段历史，只记日志对比，不改任何执行结果）。
    # 见 agent/execution/shadow_eval.py。
    LOOP_ENGINE_SHADOW_ENABLED: bool = False
    # 批次F 阶段一：三重终止条件接线开关（docs/phase2/plan.md §2.1）。默认关闭
    # = _agent_loop 执行路径与现状逐字节等价（唯一差异是多一条纯函数模块的
    # import）。开启后每轮工具调用处理完毕会调用
    # agent.engine.loop.termination.evaluate 判定是否提前终止；本阶段只喂真实
    # 的 cost_usd_spent（来自 UsageMeter），没有置信度/边际收益信号来源，
    # 一律传 0.0 / 空 tuple（明确表示「未知」，不会被误判为已达标）——不在
    # 这一阶段伪造数据。见 agent/execution/runner.py::_agent_loop。
    LOOP_ENGINE_TERMINATION_ENABLED: bool = False
    # LOOP_ENGINE_TERMINATION_ENABLED 开启时喂给 TerminationPolicy 的成本硬顶
    # （美元）。0 = 不设成本终止（传 float("inf")，即这一判据在阶段一实质
    # 禁用）；>0 才作为 max_cost_usd 生效。刻意不用 termination.py 里
    # TerminationPolicy 的默认值 2.0——那是「每个 run 强制 $2 硬顶」的产品
    # 决策，不该靠一个纯函数的默认参数静默生效，必须显式配置才算数。
    LOOP_ENGINE_MAX_COST_USD: float = 0.0
    # 批次F 阶段一：同一轮内多个 tool_calls 并发执行开关。默认关闭 = 逐个
    # await（现状）。开启且这一轮的 tool_calls 全部是「无需审批的普通工具
    # 调用」（不含 handoff/子agent/命中缓存）且全部命中
    # runner._PARALLEL_SAFE_TOOLS 白名单（已核实这些 handler 只碰沙箱、不碰
    # ctx.db——AsyncSession 不支持并发使用）时才用 asyncio.gather 并发跑，
    # 写回历史的顺序仍按模型给出的调用顺序——任何一个调用需要审批，或掺杂
    # handoff/子agent/白名单外的工具，整轮退回现有的串行路径（保守取舍，见
    # agent/execution/runner.py 里对应注释）。
    LOOP_ENGINE_PARALLEL_TOOLS: bool = False
    # 批次F 阶段一：Critic 节点接线开关（docs/phase2/plan.md §2.1 交付第2条）。
    # 默认关闭 = _execute_tool 执行路径与现状逐字节等价。开启后，对
    # tools.requires_approval 为 True 的高风险调用，在现有审批判定之前
    # 先过一次 Critic（模型调用走 ModelRouter，做一次批判性提问，要求
    # 返回 {objection, confidence}）。Critic 反对且置信度达
    # LOOP_ENGINE_CRITIC_MIN_CONFIDENCE 阈值 → 直接拦下、不执行、不进入
    # 审批流；否则照常走现有审批流。模型不可用或响应解析失败一律降级为
    # 放行（不能让 Critic 故障拖垮主流程），但会显式 emit
    # "critic.unavailable"，不会悄悄冒充成功放行。见
    # agent/engine/loop/critic.py、
    # agent/execution/runner.py::Runner._run_critic。
    LOOP_ENGINE_CRITIC_ENABLED: bool = False
    # LOOP_ENGINE_CRITIC_ENABLED 开启时，Critic 反对意见需要达到多高置信度
    # 才真正拦下调用（低于阈值的反对视为噪声，只留痕不拦）。0.7 是产品侧
    # 的初始取值，不是引擎侧的默认判据——engine/loop/critic.py 的
    # should_block 本身不带默认值，必须由调用方显式传入。
    LOOP_ENGINE_CRITIC_MIN_CONFIDENCE: float = 0.7
    # 批次F wave-7 任务R 子任务1：结构化证据链接线开关
    # （docs/phase2/plan.md §2.3 交付第4条，见
    # agent/engine/harness/evidence.py 的形状 + agent/execution/
    # runner.py::Runner._record_evidence 的接线）。默认关闭 = _agent_loop
    # 执行路径与现状逐字节等价（不构造/不落 evidence.recorded 事件，唯一
    # 差异是循环体内多几行纯计算的 if 判断）。开启后每个「决策轮」
    # （一次模型响应+其工具调用处理完毕）落一条 RunEvent
    # （type="evidence.recorded"，payload=EvidenceRecord.to_dict()）。
    LOOP_ENGINE_EVIDENCE_ENABLED: bool = False
    # 批次F wave-5 任务M：workflow agent 节点接入统一 Runner 循环开关。默认
    # 关闭 = execution/workflow.py::WorkflowEngine._run_agent 执行路径与现状
    # 逐字节等价（唯一差异是多包一层 if 判断）。开启后 _run_agent 委托
    # _run_agent_unified：JSON 输出解析/skill 注入改走
    # execution/agent_loop_common.py 的共享纯函数，并接入
    # agent.engine.loop.termination（与 runner.py::Runner._agent_loop 用的是
    # 同一个纯函数模块）在 LOOP_ENGINE_TERMINATION_ENABLED 开启时按 cost_usd
    # 判定提前终止。精读结论：runner.py 的 Runner._agent_loop 深度耦合 Run
    # 领域模型（session_id 取历史、MemoryService、按 run_id 做的
    # checkpoint/BudgetGuard）且自行 db.commit、假设独占 session，与
    # workflow 多协程共享同一 db session（受 _db_lock 保护）的纪律冲突——
    # 直接把 Runner 整个循环类接进 workflow 节点在不改 runner.py 的前提下
    # 判定不安全，因此本开关只接线两套循环中可安全共享的纯函数部分，月度
    # 配额检查/usage 记账/max_turns/mcp 工具暴露仍在 _run_agent_unified 内
    # 显式重做以保证与关闭态语义等价。见
    # agent/execution/workflow.py::_run_agent_unified 的详细说明。
    WORKFLOW_AGENT_NODE_UNIFIED_RUNNER: bool = False
    # Semantica 集成 Phase 3：开启后 worker 与 workflow agent 节点都经
    # SemanticaContextStrategy 装配上下文——以最近消息为 query 经 MCP
    # 调 Semantica find_precedents 取语义决策先例，映射成 MemoryItem 后
    # 走与 DefaultContextStrategy 同款 budget 装箱。Semantica 不可达时
    # 静默回落预取的词法 memory_items（见 semantica_strategy.py）。默认关：
    # 部署层在 docker-compose.semantica 服务就绪 + seed_semantica_mcp.py
    # 注册 McpServerDef 后再开。Nacos thor-config 可覆盖。
    SEMANTICA_CONTEXT_ENABLED: bool = False
    # B8: Thor Agent 通过 Commerce Catalog owner API 消费事件并生成 Signals。
    # 默认关闭；开启后 thor.main 起常驻 worker。见 thor/packs/commerce/event_signal_feed.py。
    # B6-3 SecretBox 主密钥（逗号分隔的 Fernet key，第一个加密、其余仅解密
    # ——轮换期新旧并存）。未配置时管理端拒绝录入通道密钥，绝不降级存明文。
    SECRET_ENCRYPTION_KEYS: str = ""
    RUN_LOCK_TTL: int = 900
    AGENT_DELEGATION_MAX_DEPTH: int = 8
    AGENT_DELEGATION_TIMEOUT_SECONDS: int = 900
    PAUSED_RUN_MAX_DAYS: int = 7
    CHECKPOINT_S3_THRESHOLD_MESSAGES: int = 150
    CHECKPOINT_INLINE_TAIL_MESSAGES: int = 20
    FLINK_DEPLOYMENT_TARGET: str = "local"  # local | application
    FLINK_CHECKPOINT_URI: str = "file:///opt/flink/checkpoints"
    PLATFORM_ADMIN_EMAILS: str = ""

    # --- lane D flags ---
    # 3A0-3：事件 schema v3（RUN_EVENT_V3，见 app/eventbus/schemas.py）。默认
    # False——staging 先行验证 audit-writer/relay/Flink 不因新字段重启故障，
    # prod 由部署层开（batch3A-plan §2.3 Feature Flag 行）。关闭时
    # build_run_event()/publish_run_event() 与升级前逐字节等价。
    EVENT_SCHEMA_V3_ENABLED: bool = False

    # 3A1-1：ERP 领域事件（DOMAIN_EVENT_V1）落地的 Kafka topic 名，见
    # app/eventbus/kafka_client.py TOPICS["domain-events"]。
    KAFKA_TOPIC_DOMAIN_EVENTS: str = "domain-events"

    # 3A1-2：outbox 发布循环的 Kafka sink 双写开关。默认 False——影子期先在
    # staging 打开观察（batch3A-plan §3.2）；PG outbox 表仍是唯一事实源
    # （ADR-24），Kafka 只是传输。关闭时 Redis 路径（MAPstore/services/shop_erp/
    # events.py::publish_pending_events）与升级前逐字节等价：不调用 Kafka
    # producer、不写 kafka_published_at。
    DOMAIN_EVENTS_KAFKA_ENABLED: bool = False

    # 3A3-1：Raw Lake 三桶分层（batch3A-plan §5，plan.md §6.1 L2）。现有
    # `agent-artifacts`（S3_BUCKET）桶不动——artifact/checkpoint/商品图仍
    # 原地；这三个是新桶，见 app/infra/lake.py 模块 docstring 的分层与不可
    # 变前缀约定。
    LAKE_RAW_BUCKET: str = "thor-raw"
    LAKE_DATASETS_BUCKET: str = "thor-datasets"
    LAKE_MODELS_BUCKET: str = "thor-models"

    # 3A3-2：轨迹归档 NDJSON 之外追加同分区布局的 Parquet 双写（thor-raw/
    # trajectories/...），见 app/platform_services/trajectory_archive.py。
    # 默认开——本机 compose 栈验证期（ADR-01），失败不影响 NDJSON 主路径
    # （best-effort 惯例，同 S3 put 失败仍落库的既有纪律）。
    TRAJECTORY_PARQUET_ENABLED: bool = True

    # 3A3-3：事件归档 job（app/eventbus/event_archiver.py）——消费
    # run-events + domain-events 两 topic，攒批落 thor-raw/events/。默认
    # 关闭：等 3A2 会话的本机 kafka 栈验证通过后再开（与该会话在 compose/
    # kafka 拓扑上的协作点，见任务报告）。
    EVENT_ARCHIVER_ENABLED: bool = False

    # 3A6-3：ERP 统计端点第一批切至 Doris 查询服务层
    # （app/analytics/service.py）的总开关。默认 False——本机
    # docker-compose 栈验证期间显式开启（同 ADR-01 惯例），prod 开启前置
    # 是 3A7 ODS/DWD 数据质量 + 3I0 Metric Registry 口径拍板都过了。
    # 开启后，stats/overview 与 stats/trend 两个端点各自在自己的取数
    # 分支里 try Doris、except 时记 warning 日志并回落 PG 直查旧实现——
    # 不静默返回空数据，也不让 Doris 故障变成用户可见的 500。
    # 【2026-08-17 更新】原注释写的是「analytics/overview 端点不受本旗标
    # 影响……本批次固定走 PG，留给下一批」——那一批已经做完（3A 收尾清单
    # 第②项）：ods_analytics_events 已建（backend/analytics/ddl/
    # 008_ods_analytics_events.sql）+ pg_sync job 已接，analytics/overview
    # 现在**复用本旗标**（没有新增字段），行为与另两个端点一致：开启后
    # try Doris、except 记 warning 并回落 PG 直查旧实现。
    # 所以本旗标现在覆盖 stats/overview、stats/trend、analytics/overview
    # 三个端点。
    ANALYTICS_VIA_DORIS_ENABLED: bool = False

    # 3I2/3I3：统一 Data API 迁移开关。默认开启，所有已迁端点先经
    # Metric Registry/Data API；``ANALYTICS_VIA_DORIS_ENABLED`` 保留为旧
    # 3A 兼容开关（开启它也会强制走 Data API）。PG 只作为显式的迁移期
    # fallback，关闭下项即可 fail-loud 地验证直查已收敛。
    ANALYTICS_DATA_API_ENABLED: bool = True
    ANALYTICS_PG_FALLBACK_ENABLED: bool = False

    # 3A2-6：domain-events Avro→JSON 桥接（analytics/ingest/
    # domain_events_bridge.py）的常驻模式。一次性模式（run_bridge_once）
    # 3A2-3 交付时已真机验证；常驻 bridge_loop() 默认关闭——需要
    # DOMAIN_EVENTS_KAFKA_ENABLED 先开（否则 domain-events topic 无源可
    # 消费），且 Doris 侧 rl_fact_domain_events routine load 已指向
    # domain-events-json 才有意义打开。关闭时不建立任何 Kafka 连接。
    DOMAIN_EVENTS_BRIDGE_ENABLED: bool = False

    # 3A1-3：domain-events 影子对比两周调度（app/eventbus/
    # domain_events_shadow.py）。按周期消费 domain-events + 取同窗口 outbox
    # 候选做逐条核对，落报告到 docs/phase3/evidence/。默认关闭——同上，
    # 依赖 DOMAIN_EVENTS_KAFKA_ENABLED 先打开才有真实双写流量可比对。
    DOMAIN_EVENTS_SHADOW_REPORT_ENABLED: bool = False
    DOMAIN_EVENTS_SHADOW_INTERVAL_SEC: int = 3600

    # --- lane P flags ---
    # 3A0-8（二期结项结转-6）：guard_metrics 定时消费器。F-23/F-24 把
    # 「评估+告警」「劣化→回滚」都接线完成了，但截至本任务之前只有手动
    # 触发点（execution/guard_metrics_hook.py）——prod 六个引擎旗标已全部
    # 打开，守护指标却靠人手动调用才生效，等于裸奔。默认开 = 止血项，
    # 不是常规灰度开关。
    GUARD_METRICS_TIMER_ENABLED: bool = True
    GUARD_METRICS_INTERVAL_SEC: int = 300

    # 3A0-5：Outcome 结算器窄通路（学习链第一断点——decision_outcomes 建表
    # 至今零写入方，settle_at 无人扫，feeds_rsi 恒 False）。默认开：与
    # guard_metrics 定时器同一止血逻辑，关闭没有任何副作用（不写库、不发
    # 事件），开着才是「不再继续丢数据」的默认态。见
    # agent/intelligence/outcome/settler.py。
    OUTCOME_SETTLER_ENABLED: bool = True
    OUTCOME_SETTLER_INTERVAL_SEC: int = 300

    # 3A6-2（ADR-21）：PG 明细表清理任务（agent/intelligence/governance/
    # retention.py）。默认 **False**——与 GUARD_METRICS_TIMER_ENABLED/
    # OUTCOME_SETTLER_ENABLED 的"默认开=止血"正相反：本任务是删除类操作,
    # 开错了没有 undo,默认关是纪律,不是保守走过场（该模块 docstring 有
    # 完整论证）。生产要打开前置：先跑过 dry_run 级别的验证（本任务测试
    # 覆盖批量/窗口语义,不代表生产数据分布已验证过）。
    RETENTION_SWEEPER_ENABLED: bool = False
    RETENTION_SWEEPER_INTERVAL_SEC: int = 3600

    # 3A6-2 收尾项：Doris routine load 存活监控（analytics/ingest/
    # routine_load_monitor.py）。默认开——它只读状态不写数据，且它要堵的是
    # "DROP TABLE 静默废掉 job 无人看见"这类事故，关闭的话缺口重现；必须
    # 默认开（与 GUARD_METRICS_TIMER_ENABLED/OUTCOME_SETTLER_ENABLED 的"默认开
    # =止血"同一类属）。关闭仅用于测试隔离。
    ROUTINE_LOAD_MONITOR_ENABLED: bool = True
    ROUTINE_LOAD_MONITOR_INTERVAL_SEC: int = 120

    # --- lane E flags (3B) ---
    # 3B1-3：LLM Judge / Pairwise Judge 的 suite 白名单灰度（JSON 数组
    # 文本，如 '["commerce.pricing"]'）。**策略语义在服务层，不在这里**：
    # 解析结果为空列表 → 不触发 Judge 调用（prod 默认关，与
    # ERP_AI_ENABLED 等旗标"默认关闭、显式开启才生效"的惯例一致）；非空
    # → 传给 Judge 构造函数的 allowed_suites 参数。解析与"默认配置下不调
    # Judge"这条策略判断在 app.runtime.judge_adapter
    # （parse_allowed_suites/judge_enabled_for_suite），engine 侧
    # ``agent.engine.eval.judge._permits_suite`` 对"空 frozenset=不限制"的
    # 机制语义不受本旗标影响——那是已构造好的 Judge 内部的判定,与"要不要
    # 构造 Judge"这个更早的服务层决策是两层不同的默认方向,互不覆盖。
    EVAL_LLM_JUDGE_SUITES: str = "[]"

    @classmethod
    def settings_customise_sources(
            cls, settings_cls, init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, _CorsAllowlistEnvSource(settings_cls),
                dotenv_settings, file_secret_settings)

    @field_validator("JWT_KEYS", "CORS_ORIGINS", "TRUSTED_HOSTS",
                     "STOREFRONT_PREVIEW_FRAME_ANCESTORS", mode="before")
    @classmethod
    def _parse_json_list_or_dict(cls, v: Any):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                # Docker Compose interpolation can deserialize a JSON-looking
                # list into ``[https://a,https://b]`` before placing it in a
                # container environment.  It is still an explicit allow-list,
                # just no longer valid JSON.  Recover only that narrow shape;
                # all other malformed settings retain Pydantic's normal
                # fail-closed validation behavior.
                raw = v.strip()
                if raw.startswith("[") and raw.endswith("]"):
                    values = [item.strip().strip("'\"")
                              for item in raw[1:-1].split(",")]
                    if values and all(values):
                        return values
                return v
        return v

    @field_validator("STOREFRONT_PREVIEW_FRAME_ANCESTORS")
    @classmethod
    def _validate_storefront_preview_frame_ancestors(cls, values: list[str]) -> list[str]:
        """Accept only CSP-safe same-origin or absolute-origin ancestors."""
        if not values:
            raise ValueError("STOREFRONT_PREVIEW_FRAME_ANCESTORS must not be empty")
        normalized: list[str] = []
        for value in values:
            source = value.strip()
            if source == "'self'":
                normalized.append(source)
                continue
            parsed = urlsplit(source)
            if (parsed.scheme not in {"http", "https"} or not parsed.netloc
                    or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
                raise ValueError(
                    "STOREFRONT_PREVIEW_FRAME_ANCESTORS entries must be 'self' or an absolute origin")
            normalized.append(f"{parsed.scheme}://{parsed.netloc}")
        return list(dict.fromkeys(normalized))

    @field_validator(
        "AGENT_DELEGATION_MAX_DEPTH",
        "AGENT_DELEGATION_TIMEOUT_SECONDS",
        mode="before",
    )
    @classmethod
    def _validate_positive_agent_delegation_integer(cls, value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("Agent delegation limits must be positive integers")
        if isinstance(value, str):
            try:
                parsed = int(value.strip())
            except ValueError as exc:
                raise ValueError(
                    "Agent delegation limits must be positive integers") from exc
        elif isinstance(value, int):
            parsed = value
        else:
            raise ValueError("Agent delegation limits must be positive integers")
        if parsed <= 0:
            raise ValueError("Agent delegation limits must be positive integers")
        return parsed

    @model_validator(mode="after")
    def _production_hardening(self):
        if self.ENV != "production":
            return self
        role = (self.SERVICE_ROLE or "").strip().lower()
        shop_role = role in {
            "shop-catalog", "shop-order", "shop-support", "shop-erp",
        }
        problems = []
        if (self.JWT_SECRET in ("dev-secret", "dev-only-secret",
                               "dev-only-secret-change-in-production")
                or len(self.JWT_SECRET) < 32):
            problems.append("JWT_SECRET must be >=32 bytes and non-default")
        if "*" in self.CORS_ORIGINS:
            problems.append("CORS_ORIGINS must not contain '*'")
        if "*" in self.TRUSTED_HOSTS:
            problems.append("TRUSTED_HOSTS must be explicit")
        # Commerce services neither run Agent sandboxes nor consume Kafka.
        # Requiring those unrelated secrets/options previously encouraged
        # operators to leave the shop containers in ENV=dev.  Platform and
        # Agent processes retain the original full production contract.
        if not shop_role:
            if self.KAFKA_SECURITY_PROTOCOL == "PLAINTEXT":
                problems.append("Kafka must use SASL_SSL in production")
            if self.SANDBOX_BACKEND not in ("k8s", "docker"):
                problems.append("SANDBOX_BACKEND must be 'k8s' or 'docker' in production")
            if self.SANDBOX_BACKEND == "docker" and self.SANDBOX_DOCKER_ALLOW_NET:
                problems.append("SANDBOX_DOCKER_ALLOW_NET must be false in production")
        if not self.INTERNAL_TOKEN or len(self.INTERNAL_TOKEN.encode("utf-8")) < 32:
            problems.append("INTERNAL_TOKEN required (>=32 bytes)")
        cross_tokens = []
        for name in ("THOR_COMMERCE_SERVICE_TOKEN", "COMMERCE_THOR_CONNECTOR_TOKEN",
                     "COMMERCE_THOR_ANALYTICS_TOKEN", "COMMERCE_THOR_MODEL_TOKEN"):
            token = getattr(self, name)
            if token and (len(token.encode("utf-8")) < 32 or token == self.INTERNAL_TOKEN
                          or token in cross_tokens or any(char.isspace() for char in token)):
                problems.append(f"{name} must be independent and >=32 bytes")
            if token:
                cross_tokens.append(token)
        if (self.THOR_COMMERCE_SERVICE_TOKEN and self.COMMERCE_THOR_CONNECTOR_TOKEN
                and self.THOR_COMMERCE_SERVICE_TOKEN == self.COMMERCE_THOR_CONNECTOR_TOKEN):
            problems.append("Cross-app connector credentials must be independent")
        if self.THOR_COMMERCE_SERVICE_TOKEN and not self.THOR_COMMERCE_SERVICE_IDENTITY:
            problems.append("THOR_COMMERCE_SERVICE_IDENTITY is required")
        if not self.SECURE_COOKIES:
            problems.append("SECURE_COOKIES must be true")
        if not shop_role and len(self.RISK_WEBHOOK_SECRET) < 32:
            problems.append("RISK_WEBHOOK_SECRET must be >=32 bytes in production")
        if role in {"", "api", "platform", "shop-erp"}:
            if len(self.ERP_SUPPLIER_WEBHOOK_SECRET) < 32:
                problems.append("ERP_SUPPLIER_WEBHOOK_SECRET must be >=32 bytes in production")
        if role in {"", "api", "platform", "shop-order"}:
            shop_url = self.SHOP_PUBLIC_URL.strip().rstrip("/")
            parsed_shop_url = urlsplit(shop_url) if shop_url else None
            if not shop_url:
                problems.append("SHOP_PUBLIC_URL is required for production checkout redirects")
            elif (parsed_shop_url.scheme != "https" or not parsed_shop_url.netloc):
                problems.append("SHOP_PUBLIC_URL must be an absolute HTTPS URL")
            elif (parsed_shop_url.hostname or "").lower() in {
                    "localhost", "127.0.0.1", "::1"}:
                problems.append("SHOP_PUBLIC_URL must not point to localhost")
        if role == "shop-order" and not self.SECRET_ENCRYPTION_KEYS.strip():
            problems.append(
                "SECRET_ENCRYPTION_KEYS is required for production payment-channel custody")
        if role == "shop-order":
            webhook_secrets = [item.strip() for item in
                               self.STRIPE_SHOP_WEBHOOK_SECRET.split(",")
                               if item.strip()]
            if (not webhook_secrets or any(
                    not item.startswith("whsec_") or len(item) < 16
                    for item in webhook_secrets)):
                problems.append(
                    "STRIPE_SHOP_WEBHOOK_SECRET requires one or more valid whsec_ values")
        if problems:
            raise RuntimeError("PRODUCTION CONFIG REFUSED:\n- " + "\n- ".join(problems))
        return self

    class Config:
        env_file = ".env"


def load_nacos_overrides() -> dict[str, Any]:
    """从 Nacos 配置中心拉取 JSON 配置，返回可覆盖 settings 的 dict。

    仅当 NACOS_ENABLED=true 时生效；Nacos 不可达 / 配置缺失时静默降级
    （返回空 dict，保持本地 .env 配置继续工作）。
    """
    if not settings.NACOS_ENABLED:
        return {}
    try:
        from thor.core.nacos_client import NacosClient
        nc = NacosClient(
            server=settings.NACOS_SERVER,
            namespace=settings.NACOS_NAMESPACE,
            username=settings.NACOS_USERNAME,
            password=settings.NACOS_PASSWORD,
        )
        data = nc.get_config_json(settings.NACOS_DATA_ID, settings.NACOS_GROUP)
        nc.close()
        if not data:
            log.warning("nacos config '%s' empty or missing; using local .env",
                        settings.NACOS_DATA_ID)
            return {}
        # 仅采纳 settings 中已声明的字段，忽略未知键（防配置漂移）
        known = settings.model_fields.keys()
        credential_fields = {"INTERNAL_TOKEN", "THOR_COMMERCE_SERVICE_TOKEN",
                             "THOR_COMMERCE_SERVICE_IDENTITY", "COMMERCE_THOR_CONNECTOR_TOKEN",
                             "COMMERCE_THOR_ANALYTICS_TOKEN", "COMMERCE_THOR_MODEL_TOKEN"}
        overrides = {k: v for k, v in data.items() if k in known and k not in credential_fields}
        log.info("nacos config applied: %d keys (from %s)",
                 len(overrides), settings.NACOS_DATA_ID)
        return overrides
    except Exception as e:
        log.warning("nacos config load failed, using local .env: %s", e)
        return {}


settings = Settings()
_nacos_overrides = load_nacos_overrides()
if _nacos_overrides:
    settings = Settings(**{**settings.model_dump(), **_nacos_overrides})
