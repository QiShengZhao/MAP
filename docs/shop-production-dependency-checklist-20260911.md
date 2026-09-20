# MAP 商城生产外部依赖与发布授权清单

更新时间：2026-09-11

## 1. 使用范围与结论

本文是 T00/T17 的生产外部依赖和发布授权清单。它只读取并引用仓库现有配置、发布 runbook、状态矩阵和证据 manifest，不把未授权的外部资源写成代码 TODO，也不把本地或隔离环境证据写成生产通过。

当前结论：生产放行条件尚未满足。

- `docs/shop-development-evidence-manifest-20260911.json` 明确记录生产部署、生产备份、真实支付、真实物流 provider、真实税务 provider 均未完成，`P=0`。
- `docs/shop-development-status-20260911.md` 的 `C/S/P` 定义中，`C` 是代码/契约证据，`S` 是本机隔离服务、数据库或真实 Chrome 证据，只有 `P` 才是已授权生产入口部署并验证；当前没有任何 `P`。
- `docs/phase2/runbooks/shop-production-release.md` 要求生产密钥、四个商城数据库备份与恢复演练、专属 schema gate、生产 release gate、sandbox 交易烟测及不可变镜像 SHA 均完成后才能发布。
- 本次未运行服务、未调用外部 provider、未执行生产命令、未创建或消费生产数据、未执行 Git。

产品边界必须保持一致：ERP 是桌面网页版，ERP 路由、运营、装修器和 ERP 验收只做桌面浏览器验证；Shopfront 支持桌面和移动浏览器；ERP 装修器内的 390px 画布只是买家 Shopfront 移动预览，不是手机版 ERP，也不产生手机版 ERP 发布门禁。

## 2. 状态和责任约定

| 标记 | 含义 |
| --- | --- |
| `C` | 仓库代码、契约、类型检查、构建或后端测试事实 |
| `S` | 本机隔离 SQLite/PostgreSQL、真实服务、Chrome Playwright、性能或迁移演练事实 |
| `P` | 已授权生产部署，并在真实生产入口完成验证 |
| 未授权 | 需要业务/运维/法务/供应商授权或 secret，目前不能作为上线事实 |

以下各项的“验证入口”是待授权后的操作入口；本次没有执行这些生产验证。生产 secret 只应进入批准的密钥管理系统或权限为 `0600` 的外置环境文件，不得进入仓库、截图、日志或命令历史。

## 3. 生产依赖清单

### 3.1 域名、TLS、CDN 与公网入口

- 当前代码/配置支持事实：发布 runbook 以 `SHOP_BASE_URL=https://...` 作为生产 release gate 入口；双端运行时配置支持 `PUBLIC_API_BASE`、`PUBLIC_BASE_URL`，服务支持显式 `CORS_ORIGINS`、`TRUSTED_HOSTS`、安全 Cookie 和 preview frame ancestor；Kubernetes 拓扑声明 nginx Ingress、商城路径路由和 `/internal` 不公开。配置生产校验拒绝通配 CORS/Trusted Hosts。证据等级最高仍是 `C/S`，没有生产入口证据。
- 当前缺少或未授权：正式 Shopfront 域名、ERP 域名/路径、API 网关域名、DNS 托管权限、证书签发与续期责任、TLS 私钥托管、CDN/WAF 配置、缓存失效策略、真实 CORS/Trusted Hosts allowlist、origin health check 和流量切换权限。 inspected 的 `backend/deploy/k8s-shop.yaml` 仅给出 nginx Ingress 拓扑与服务路由，没有证明已绑定生产 host 和证书。
- 所需 secret/外部决策类别：域名/DNS 账号、TLS 证书或证书管理器授权、CDN/WAF origin 与缓存规则、正式公网 URL、允许的来源和受信 Host 列表、隐私/缓存规则审批；不在本文记录任何 secret 值。
- fail-closed 行为：生产 release gate 遇公开 API 非 2xx、非法 JSON、构建/边界/支付门禁失败即阻断；生产配置必须使用显式来源而不是 `*`。入口未完成时不得把本地 `localhost` 默认 URL 当作生产入口，也不得开放收款。
- 验证入口：授权后运行 `PYTHON=.venv-test/bin/python SHOP_BASE_URL=https://<approved-shop-domain> backend/scripts/shop_release_gate.sh`；另由入口负责人执行 DNS、TLS、CDN/WAF、真实 Shopfront 桌面/移动和 ERP 桌面入口检查。对应发布规则见 `docs/phase2/runbooks/shop-production-release.md`。
- 回滚责任：发布负责人负责回切上一个不可变应用 SHA 和 CDN origin；DNS/TLS/CDN 负责人负责证书、路由和缓存回退；数据库 owner 不通过 CDN 回滚掩盖数据问题。

### 3.2 PostgreSQL、Redis 与对象存储

- 当前代码/配置支持事实：配置支持 Catalog、Order、Support、ERP 垂直数据库 URL，并以 `DB_ALLOW_SHARED_FALLBACK=false` 约束生产跨域数据库凭据；Kubernetes 为各服务引用独立 secret，并为 `/healthz`、`/readyz` 配置探针；专用 `commerce-schema-release` 只接受 Order/ERP owner admin URL。Redis 客户端使用 `REDIS_URL`；对象存储使用 S3 兼容 endpoint、access key、secret key 和 bucket，支持对象读写、删除、存在性和预签名 URL。T17 隔离 HTTP 证据显示 Redis 不可用时 `readyz=503`，不是生产可用性证明。
- 当前缺少或未授权：四个正式 PostgreSQL 实例或明确的物理库归属、runtime/owner/RLS 角色、网络白名单、连接池容量、正式 Redis 高可用实例、TLS/ACL、正式 S3 兼容对象存储、桶/前缀隔离、生命周期和跨区域复制；当前配置中的 `localhost`、`minioadmin`、`agent-artifacts` 是开发默认值，不能直接用于生产。
- 所需 secret/外部决策类别：四类数据库 runtime/admin 连接串、Redis URL/认证、S3 endpoint/access/secret/bucket、证书 CA、网络访问策略、RPO/RTO、容量和保留期；数据库 owner 需批准迁移窗口和 RLS 复核责任。
- fail-closed 行为：跨服务数据库凭据不得共享回退；缺少专属 schema owner URL 时不得执行通用 `init_db.py`、通用 `alembic upgrade head` 或跨域迁移；依赖不可用时 readiness 及安全错误路径应阻断放行，不以 SQLite、共享库、MinIO 默认凭据或本地缓存替代生产依赖。
- 验证入口：按 runbook 对 Catalog、Order、ERP、Support 分别执行 `backend/scripts/shop_backup.sh` 前的连接与权限检查；对已有 Order/ERP 执行 `docker compose --env-file /etc/map/shop-production.env --profile commerce-release run --rm commerce-schema-release`，再执行 `verify --target order` 和 `verify --target erp`；入口探针检查 `/healthz`、`/readyz`。本次均未执行生产连接。
- 回滚责任：DBA/数据库 owner 负责迁移、RLS、恢复和数据一致性；平台运维负责 Redis/S3 基础设施；发布负责人负责停止写流量、回退应用并协调恢复，应用镜像回滚不能替代数据库恢复。

### 3.3 支付账户、Checkout 与 Webhook

- 当前代码/配置支持事实：Stripe 适配器要求 `STRIPE_SHOP_KEY`，Checkout 返回必须包含真实 `provider_ref` 和 `https://` URL，退款必须包含真实退款 ID 和合法状态；Webhook 必须验签，非法签名与损坏报文的处理路径区分；`WEBHOOK_ALLOW_LOCAL_HTTP=false`；生产 provider 注入被禁止，测试注入只限显式 test/dev。T04/T13 只有代码和隔离证据，manifest 明确未真实支付、退款或 provider confirmed。
- 当前缺少或未授权：正式 Stripe/支付账户、商家/平台收款与结算主体、live secret key、webhook endpoint、webhook signing secret、事件重投权限、退款与争议处理权限、货币/国家/支付方式开通、sandbox 账号和最小金额烟测授权。不得用测试 key 结果宣称真实收款。
- 所需 secret/外部决策类别：`STRIPE_SHOP_KEY`、`STRIPE_SHOP_WEBHOOK_SECRET` 及密钥轮换方案、支付账户/KYC/结算主体、支付国家和币种、退款授权矩阵、webhook 公网 URL；只登记类别，不暴露值。
- fail-closed 行为：provider 未配置、响应缺少 provider ID/HTTPS URL、Webhook 验签失败、事件不是已确认的一次性支付或金额/订单映射不安全时，不创建已支付订单、不开放真实收款；只允许明确授权的 sandbox 烟测，不允许以 stub 或 `route.fulfill` 作为支付完成证据。
- 验证入口：生产前按 runbook 仅使用支付方 sandbox 创建最小金额订单，验证支付回调、订单 paid、发货、退款、退款 ID、审计和金额守恒；再检查真实 webhook endpoint 的验签、重投和幂等。runbook 要求未配置 sandbox 凭据时只能开放内测，不能开放真实收款。本次未执行。
- 回滚责任：支付/财务 owner 负责暂停收款、撤销或轮换 key、处理 webhook 重投与对账；订单 owner 负责冻结订单状态写入和幂等修复；发布负责人负责入口切流，不能人工伪造 paid/refund 状态。

### 3.4 物流、运费、税务与关税 provider

- 当前代码/配置支持事实：Shopfront 运费报价按目的地、商家、商品集合、revision 形成请求身份，变更目的地/购物篮会取消旧请求，不把过期缓存当作当前报价；ERP/Order 拓扑已有 Track17、YunExpress、4PX 等配置位。税费模块支持 DDP/DDU、含税/不含税、de minimis、税率快照和整数分计算；缺少税规时返回 DDU/零代收，不把 `0` 当作已预付。T12/T13 的本地/隔离证据不等于真实承运商、海关或税务 provider 通过。
- 当前缺少或未授权：承运商/聚合物流正式账户、报价与追踪 API、回调签名和回调公网入口、真实国家/仓库/服务区、重量尺寸和计费规则、运费/时效 SLA；税务/关税 provider、税号/IOSS/VAT 登记、国家税率与起征点、申报主体、DDP/DDU 与 incoterm 政策、合规审批。
- 所需 secret/外部决策类别：Track17/YunExpress/4PX 等对应 API 凭据和 webhook secret、provider base URL、税务 provider 凭据、税号/注册信息、服务国家、仓库与退货地址、计费和时效表、incoterm/税价展示规则；不记录实际值。
- fail-closed 行为：报价请求过期或目的地/购物篮变化时不能沿用旧报价；未配置税规时不把税费计入 DDU 应付金额，不声称平台代收；provider 报价/追踪/税费异常时必须显示可识别的不可用状态，不能用平台总量、历史阈值、静态 demo 费率或假回调补齐。
- 验证入口：授权后从 Shopfront checkout 的真实目的地报价入口验证多商家、目的地切换、过期响应和错误恢复；执行 ERP 桌面订单/履约入口的真实 provider sandbox callback；逐国家验证 DDP/DDU、含税价、de minimis、退款税额和订单快照。现有发布规则和 `MAPstore/webfront/apps/shopfront/acceptance/shipping-quote-real-browser.playwright.mjs` 可作为入口参考；本次未调用 provider。
- 回滚责任：物流 owner 负责停用 provider、回退费率/路由和追踪回调；税务/法务 owner 负责冻结受影响国家、修正政策并确定订单补救；订单 owner 负责保持已落库税费快照，不直接重算历史订单。

### 3.5 邮件、短信和通知

- 当前代码/配置支持事实：认证和通知配置支持 SMTP、UniSMS、Twilio、LINE、WhatsApp；Kubernetes Order secret 已列出 SMTP 配置项；`REQUIRE_EMAIL_CODE=true`，短信 provider 缺失时手机号发码返回 `503`，非生产环境才允许日志降级。隐私政策列出邮件、短信和第三方登录处理方，但这只是仓库现有文本，不是 provider 授权。
- 当前缺少或未授权：生产 SMTP/邮件服务账户、发件域验证与 DKIM/SPF/DMARC、退信/投诉处理、短信 sender/signature 与国家合规、LINE/WhatsApp business 账号、模板和通知偏好、真实收件人测试授权。
- 所需 secret/外部决策类别：`SMTP_HOST/PORT/USER/PASSWORD/FROM`、UniSMS/Twilio/LINE/WhatsApp 凭据、发件域、模板、发送国家和频率限制、退订与通知偏好；不暴露 secret 值。
- fail-closed 行为：生产不能把验证码或通知降级为日志；provider 缺失或发送失败时认证/通知接口应返回安全错误并保持未验证状态，不把发送成功写成事实；访问令牌不进入消息 payload 或日志。
- 验证入口：授权后用真实但受控的测试邮箱/手机号验证注册验证码、订单状态、退款/售后通知、退信与重试；检查服务端审计与脱敏日志。现有 `backend/tests/test_email_code.py` 只提供代码/隔离级证据，本次未发真实消息。
- 回滚责任：身份/通知 owner 负责停用通道、轮换凭据和处理退信；法务/隐私 owner 负责通知内容与同意范围；发布负责人负责关闭受影响入口，不通过日志人工确认用户已收到。

### 3.6 监控、日志、告警与容量

- 当前代码/配置支持事实：T17 已有 request ID/correlation ID、结构化安全错误、`/healthz`、`/readyz`、安全响应头和真实隔离 HTTP 证据；T15 已有低基数异常信号、稳定 dedupe key 和脱敏约束的适配层。现有状态记录仍明确生产日志采集、指标持久化、告警平台、跨进程去重和真实容量入口未接入/未验证。
- 当前缺少或未授权：生产日志接收与留存、APM/metrics backend、告警规则和 paging 通道、值班表、SLO/SLI、支付/订单/库存/物流/税务关键指标、容量与压测入口、日志脱敏和审计访问权限。
- 所需 secret/外部决策类别：日志/metrics/APM endpoint 与 token、告警 webhook、值班组、保留期、采样率、SLO 阈值、PII/支付数据禁止项、告警升级路径；不记录值。
- fail-closed 行为：健康检查失败、Redis 不可用、限流依赖失败和未知错误保持结构化安全 `503`，不泄露凭据、堆栈、PII 或完整支付载荷；监控未接通时不应把“没有告警”解释为“服务健康”，发布门禁应阻断生产放量或仅允许受控内测。
- 验证入口：授权后检查 `/healthz`、`/readyz`、请求 ID 透传、限流依赖故障和未知路由；在生产观测平台确认日志、指标、告警、去重和 paging 到达。T17 的隔离证据只作基线，本次未连接生产观测平台。
- 回滚责任：SRE/值班 owner 负责告警路由、采样和降级；安全 owner 负责脱敏与访问审计；发布负责人在观测盲区下负责停止放量并回到上一稳定 SHA。

### 3.7 备份、恢复与灾备

- 当前代码/配置支持事实：`backend/scripts/shop_backup.sh` 使用 `pg_dump --format=custom --no-owner --no-acl`，生成 SHA-256 清单并将 dump/manifest 设为 `0600`；发布 runbook 要求 Catalog、Order、ERP、Support 四库分别备份，复制到异机加密存储，并用隔离数据库做 restore drill。T17 manifest 记录的是本地迁移/备份演练，不是生产备份完成。
- 当前缺少或未授权：生产四库备份权限和计划、异机/跨区域加密存储、KMS、密钥托管、备份保留策略、RPO/RTO、恢复窗口、恢复演练审批、恢复后业务验收和灾备值班责任。
- 所需 secret/外部决策类别：四库只读/备份连接、对象存储或备份仓库凭据、KMS key reference、加密和保留策略、RPO/RTO、演练数据范围、停止写流量授权；只登记类别。
- fail-closed 行为：没有可验证的备份清单、SHA-256、恢复演练日志或缺少迁移数据库 URL 时，备份/发布门禁失败，不继续 schema release；恢复前停止写流量，不以应用镜像回滚掩盖数据损坏，不覆盖未验证备份。
- 验证入口：按 runbook 对四库分别运行 `backend/scripts/shop_backup.sh <DATABASE_URL> <OUTPUT_DIR>`，把 dump 和 SHA-256 清单放入异机加密存储；从一份最新备份在隔离库执行 `backend/scripts/shop_restore_drill.sh`，保存日志，再执行关键表/迁移 head/订单金额和租户隔离检查。本次未连接生产数据库，也未生成生产备份。
- 回滚责任：DBA/灾备 owner 负责备份、恢复、KMS 和 RPO/RTO；发布 commander 负责停写、切换和业务确认；服务 owner 负责恢复后 smoke check；任何生产恢复都需要留下审计和 rollback incident 记录。

### 3.8 生产账号、租户、商家和真实业务数据

- 当前代码/配置支持事实：ERP 桌面登录、租户/account type 校验、商家隔离、Shopfront 多商家店铺、Catalog/Order/ERP/Support 分库和 RLS 均有 `C/S` 证据；T11/T14/T16 还覆盖身份/Offer、审计、售后和同意边界。证据 manifest 同时明确生产运营权限、生产商家内容和生产入口未验证。
- 当前缺少或未授权：生产平台管理员、ERP 运营账号、商家 owner/员工角色、买家测试账号、正式 tenant/merchant ID、商家 KYC/收款主体、真实目录/价格/库存/图片/配送地址/退货地址、商家协议和导入授权；不得把隔离 seed 或 demo catalog 当成生产数据。
- 所需 secret/外部决策类别：账号邀请与 MFA、角色矩阵、租户/商家创建审批、KYC/结算资料、数据导入清单、商品/Offer/库存 owner、初始价格/货币/库存和可售国家；凭据和个人数据不进入文档。
- fail-closed 行为：未通过认证、租户、商家和权限校验时返回 401/403；没有真实目录时显示空态，不回退到 demo catalog；跨租户访问、未授权 ERP 变更、无操作者售后决策均拒绝并留下安全审计。
- 验证入口：授权后用最小真实生产测试租户/商家执行 ERP 桌面登录、店铺装修/预览/发布、Shopfront 桌面和移动浏览、精确 SKU→购物车→sandbox checkout、售后审计；删除或脱敏测试数据的责任需在验收前确定。本次未使用生产账号或商家数据。
- 回滚责任：平台/商家运营 owner 负责账号、商家数据和权限撤销；数据 owner 负责导入与删除；ERP owner 负责恢复发布 revision；发布负责人负责关闭入口，不通过删除生产数据回滚应用问题。

### 3.9 隐私、服务条款、退款/售后与市场政策

- 当前代码/配置支持事实：仓库已有 `/privacy/` 和 `/terms/` 静态页面；商城 consent 已实现明确同意、可撤回和故障时 analytics 关闭；T16 证据记录买家明确同意后才采集浏览/加购分析，撤回立即停止。税费模块区分 DDP/DDU，售后、退款、审计和归因有 `C/S` 证据。
- 当前缺少或未授权：商城专属隐私角色和处理范围、分析同意文案与地区差异、Cookie/SDK 清单、数据保留和删除时限、跨境传输/子处理方审批、服务国家、禁售品、价格/折扣/运费/时效承诺、退款/退货/争议政策、税费和 incoterm 文案、商家协议、消费者保护与市场准入审核。现有页面标题和生效日期属于仓库文本，不等于法务批准的商城上线文本。
- 所需 secret/外部决策类别：法务批准版本、经营主体/控制者信息、DPA/子处理方清单、地区化法律文本、商家政策、售后 SLA、服务国家和禁售品矩阵、价格/运费/税费展示规则；不记录个人或合同敏感值。
- fail-closed 行为：无明确同意时 analytics 默认关闭；撤回后停止采集；缺少目的国税规时不宣称已代收；政策、国家或商品资格未获批准时不开放相应市场，不用默认文本或历史阈值作商业承诺。隐私/条款不应因技术验收通过而自动视为合法可上线。
- 验证入口：授权后逐入口检查 `/privacy/`、`/terms/`、Shopfront consent/撤回、商家政策、checkout 的价格/运费/税费/退货文案；由法务和业务 owner 在真实域名上确认版本、地区和生效时间。本次未进行法务/市场批准。
- 回滚责任：法务/隐私 owner 负责撤下或替换文本、停止受影响国家/数据处理；业务 owner 负责价格、履约、退款和禁售政策；平台 owner 负责关闭入口和保留审计，不能用代码回滚替代政策决定。

## 4. 发布前不可绕过的聚合门禁

生产发布必须同时满足以下条件；缺一项时状态仍为“未授权/不可放量”，不是代码未完成：

1. 生产域名、TLS、CDN/WAF、真实 CORS/Host 和四个商城公网/内部入口经负责人验收。
2. Catalog、Order、ERP、Support 的生产数据库、RLS/runtime/owner 权限、Redis、对象存储和网络策略已批准并可连接。
3. 四库备份、SHA-256 清单、异机加密存储和 restore drill 已留证；迁移只通过专属 commerce schema release job。
4. 支付 sandbox 烟测、Webhook 验签/重投/幂等和退款金额守恒已完成；未授权真实收款前保持内测或关闭收款。
5. 物流报价/追踪、税务/关税、服务国家、DDP/DDU、价格/运费/时效和退货政策已由对应 owner 批准并完成受控验证。
6. 邮件/短信/通知真实通道、发件域和退信/投诉路径已验证；生产不允许日志降级。
7. 日志、指标、告警、值班、容量和安全审计已接入真实平台；`healthz/readyz` 及关键异常保持 fail-closed。
8. 生产管理员、ERP 桌面账号、商家/租户、目录/Offer/库存和运营权限已完成最小真实数据验收。
9. 隐私、条款、同意/撤回、市场与商家政策已得到法务和业务签字，且 Shopfront 桌面/移动、ERP 桌面边界写入验收记录。
10. 记录不可变应用 commit SHA、迁移 head、备份清单哈希、恢复演练时间、sandbox 交易编号、值班 owner 和回滚 commander。

## 5. 责任边界与回滚原则

- “未授权 provider/secret/账号/政策”是外部发布依赖，不是本轮代码开发欠项；外部授权等待期间继续做独立的 C/S 工程修复，但不能把 C/S 改写成 P。
- 生产回滚优先回退到上一个不可变应用 SHA；数据库只做经过审查的前向修复；数据损坏时先停止写流量，再从已验证备份恢复。
- 支付、物流、税务、通知和观测平台出现异常时，分别由对应 domain owner 负责停用/轮换/对账/政策冻结；发布 commander 负责总体切流和记录，不通过伪造 provider 响应、平台总量、demo catalog 或静态费率维持“通过”。
- 本清单不授权部署、不授权真实扣款、不授权真实退款、不授权生产数据导入，也不构成供应商、法务或市场批准。

## 6. 依据

- [T00/T17 机器可读证据 manifest](shop-development-evidence-manifest-20260911.json)
- [T00-T17 状态矩阵](shop-development-status-20260911.md)
- [商城生产发布门禁 runbook](phase2/runbooks/shop-production-release.md)
- `backend/deploy/k8s-shop.yaml`
- `backend/app/config.py`
- `backend/scripts/shop_backup.sh`
- `backend/app/infra/redis_client.py`
- `backend/app/infra/object_storage.py`
- `MAPstore/backend/platform_services/payment/stripe.py`
- `MAPstore/backend/platform_services/shop_tax.py`
- `MAPstore/webfront/apps/shopfront/src/api/shipping-quote.ts`
- `backend/app/static/privacy/index.html`
- `backend/app/static/terms/index.html`

