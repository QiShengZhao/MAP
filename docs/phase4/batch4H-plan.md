# Phase 4H：本地发布硬化审计与门禁

日期：2026-09-02  
范围：只读审计与本地门禁；本批不部署、不修改生产、不改 backend、两个 frontend、`package.json` 或 `README.md`。

## 结论摘要

当前结论：**BLOCKED / 不批准生产发布**。

本地可证明的项目：

- compose 配置可由 Docker Compose 解析；
- Alembic 迁移图由现有解析器证明为单一 head `0180`，共 169 个迁移且无重复 revision；
- ERP 静态入口 HTML 的 4 个 `/erp/assets/*` 引用均存在且非空；
- 平台与 shop-erp 的 `/healthz`、`/readyz` 路由存在，内部 `pipeline_health` 与 `BurnRateMonitor.alert` 实现存在；
- 发布 gate 在没有 `SHOP_BASE_URL` 时以非零码拒绝，未静默跳过真实 smoke；
- PG backup checksum / scratch-only restore 契约存在，缺少参数时两个脚本均以 usage 非零码退出；
- 11 项 auth、租户边界、幂等、金额/库存、发货回滚、secret 不回显、支付路由、六域 navigation/legacy redirect 测试进程退出码为 0。

硬阻塞：

- 没有被授权的生产 URL、真实登录会话、真实 provider/payment smoke；
- 没有真实 PG/对象存储备份工件、scratch restore readback 或 RTO/RPO 记录；
- K8s 清单只有 rolling deployment，未提供已观察的 canary、灰度指标、自动停止或回滚窗口证据；
- 没有生产等价压测、故障注入/恢复或稳定性窗口证据；
- 没有外部 Prometheus/Grafana/告警目的地的送达证据；
- 前端/后端完整测试仍需另行收口；本批定向 navigation 测试已更新为六域、legacy redirect 和权限映射契约并纳入门禁。

## 可运行的 fail-closed 审计器

新增 [scripts/verify_phase4h.py](../../scripts/verify_phase4h.py)。它不请求网络、不部署、不读取或打印 secret，仅执行本地解析/测试。它不以“某个关键词存在”作为发布证据：

- feature flag 必须匹配真实赋值语义，且 Layout 必须有实际 legacy 分支；
- Alembic 使用现有 revision 图解析器；
- 测试门禁以 pytest 进程退出码为权威（非输出关键词）；
- 静态入口解析真实 HTML 引用并检查文件存在、大小大于 0；
- compose 用 YAML 结构检查关键服务 healthcheck；
- 发布 gate、backup、restore 通过真实无参数/无目标调用证明 fail-closed；
- 未提供生产证据的项目显式输出 `BLOCKED` 并使脚本返回 1。

## 精确命令与结果

在仓库根目录运行：

```text
python3 scripts/verify_phase4h.py
```

结果：**exit 1**；本地检查 **14 项通过**，**6 项阻塞**。生产证据仍按要求硬阻断。

审计器内部使用的关键命令也可单独复核：

```text
docker compose config --quiet
# exit 0

./.venv-test/bin/python backend/scripts/check_alembic_revisions.py
# [ok] 单一 head: 0180（共 169 个迁移）
# [ok] 迁移 revision 检查通过：无重复、单一 head。

./.venv-test/bin/pytest -q --no-cov \
  backend/tests/test_erp_api.py::test_erp_requires_auth \
  backend/tests/test_erp_api.py::test_erp_member_cannot_mutate_inventory \
  backend/tests/test_erp_api.py::test_erp_fulfillment_batch_and_ship \
  backend/tests/test_erp_reliability.py::test_outbox_enqueue_is_idempotent \
  backend/tests/test_erp_reliability.py::test_oversell_rejected_no_movement \
  backend/tests/test_erp_reliability.py::test_ship_rolls_back_on_failure \
  backend/tests/test_payment_channels.py::test_create_encrypts_and_never_echoes_plaintext \
  backend/tests/test_payment_channels.py::test_missing_master_key_refuses_secret_not_degrades \
  backend/tests/test_payment_routing.py::test_named_provider_loads_db_secret_not_env \
  backend/tests/test_platform_commerce_contract.py::test_facade_has_every_legacy_commerce_url \
  backend/tests/test_mapstore_boundary.py::test_erp_navigation_separates_traditional_commerce_from_extensions
# exit 0; pytest progress reached [100%] (11 selected nodes)

# worker healthcheck is parsed from compose and must observe PID 1 plus an
# active Redis Streams workers consumer; no ps/fixed-success probe is accepted.

env -u SHOP_BASE_URL -u STRIPE_SHOP_KEY \
  -u STRIPE_SHOP_WEBHOOK_SECRET -u SMTP_HOST -u SMTP_FROM \
  -u PLATFORM_ADMIN_EMAILS bash backend/scripts/shop_release_gate.sh
# exit 1: shop release gate: SHOP_BASE_URL is required

bash backend/scripts/shop_backup.sh
# exit 2: usage (DATABASE_URL and OUTPUT_DIR are required)
bash backend/scripts/shop_restore_drill.sh
# exit 2: usage (BACKUP.dump and SCRATCH_DATABASE_URL are required)
```

另有已运行的前端批次证据：4D `46 checks`、4E `28 checks`、4G `30 checks`、ERP typecheck/build 均通过；本批不重复 build，避免把构建输出当作生产发布。

## 发布硬化审计矩阵

| 领域 | 本地证据 | 状态 | 生产前必须补齐 |
|---|---|---|---|
| Flag / rollback | 4D flag 真实关闭条件、Layout legacy 分支、4D/4G 回滚文档 | PASS（本地） | 在 staging 验证关 flag 后旧深链和权限仍可用，并留回滚观察记录 |
| Migration | revision 图单 head `0180`/169，无重复 | PASS（本地） | 在一次性 PostgreSQL staging 数据库执行 `upgrade head`，保存前后 revision 与失败恢复证据 |
| Auth / tenant | auth、member mutation refusal、commerce boundary、ERP tenant tests | PASS（本地） | 真实 PostgreSQL RLS/独立租户越权演练；SQLite/in-memory 不替代真实隔离 |
| Idempotency / money | outbox idempotency、oversell、fulfillment rollback、支付路由/金额测试 | PASS（本地） | 真实 provider/payment、重试与并发窗口、账务对账证据 |
| Static assets | ERP HTML 4 个引用逐一解析并存在、非空 | PASS（本地） | 发布工件 digest、CDN 缓存失效和真实入口 smoke |
| Health / alert | API/shop-ERP healthz/readyz，worker Redis Streams consumer probe，pipeline health，burn monitor | PASS（本地结构） | 外部指标/告警送达、依赖降级与告警恢复观察 |
| Backup / restore | backup checksum、scratch URL allowlist、无参数拒绝 | PASS（契约） | 真实 PG/object-store 工件、checksum、restore readback、RTO/RPO |
| Canary / rollback | K8s rolling manifests 可读 | BLOCKED | staging/production canary、指标门禁、自动停止、人工回滚和观察窗口 |
| Real smoke | release gate 要求 URL/支付/SMTP/管理员配置 | BLOCKED（正确 fail-closed） | 真实 URL、登录 session、provider/payment 和 checkout/ERP smoke |
| Load / chaos | 仅有测试入口 | BLOCKED | 生产等价压测、消费者/Doris/worker 故障注入、恢复与长期稳定性窗口 |

## 回滚、灰度与失败场景

- 代码/静态发布回滚：使用已审计的不可变镜像或静态工件 digest，恢复上一版本；不得仅依赖 `latest`。本地没有执行回滚。
- flag 回滚：关闭 `VITE_ERP_PHASE4D_WORKSPACE`，保留旧技术路由；关闭后的 staging 深链、导航和权限证据必须留档。
- migration 失败：停止发布，保留失败日志与数据库 snapshot；不得使用不可逆 `downgrade` 作为默认恢复方案，先按备份 restore drill 验证。
- readiness 失败：阻断流量并保留受控日志；`healthz` 仅表示进程存活，`readyz` 才是依赖就绪门禁。
- queue/worker 落后或告警：停止灰度扩大，验证 outbox/DLQ/重试与幂等，不能通过重放制造重复金额或跨租户数据。
- provider/payment/SMTP 不可用：发布 gate 必须失败；不允许 mock provider、假成功或吞掉 secret 配置错误。
- 任何跨租户、金额不守恒、资产缺失、备份 checksum 不一致或无 rollback position 的情况都应停止发布并保持 BLOCKED。

## 禁止在本批宣称已完成的项目

真实生产入口 smoke、真实登录 E2E、密钥/支付/provider 验证、压测、RTO/RPO、备份恢复、灰度、生产 rollback、外部告警送达均为 **NOT VERIFIED / BLOCKED**。本地测试和静态构建不替代这些证据。
