# Thor / Commerce 六块交付记录

日期：2026-09-28。实施在用户指定的当前 main；保留此前工作区变化。本记录区分代码交付、本地真实验证、目标环境发布，不能用其中一个替代另一个。用户随后授权提交并 push 当前工程；Git 交付收据以实际提交/远端结果为准，没有连接未知生产数据库。

## 已实现的六块工程内容

| 块 | 当前实现 | 目标环境门禁 |
| --- | --- | --- |
| 独立身份 | Commerce-only JWT + live identity；默认独立 identity/Redis/数据库；反射式 inspect/copy/verify，保留 ID/密码编码，显式 Commerce admin，旧 sessions/tokens 不迁移；不可变 identity 审计 | 历史账号清单、源/目标连接、独立 keyring/SMTP、实际复制对账 |
| 店铺与管理审计 | Catalog SellerShop/SellerShopEvent；申请、版本化审核/暂停/恢复/更新；Identity 创建自营租户与专门经营成员，Catalog 幂等 provision；Catalog/Order 管理变更同事务审计，网关按显式 tenant 汇总持久事实 | 历史 tenant kind 与店铺 manifest 对账、真实管理/经营授权清单 |
| 凭据与注册连接 | Commerce 内部、Thor 内部和跨应用凭据分离；跨应用身份/端点/作用域白名单；Agent assertion、模型、分析、Signals、Outcome 分别授权，无人类 Thor fallback | 目标 Secret 注入与轮换；不可复用另一应用 internal token |
| Signals / Outcome | ERP 已发布 outbox 观察 API，严格 provenance；Thor 按注册 binding/policy 拉取，持久游标与观察去重；Outcome 相同 payload 幂等、变化 409，缺连接保持 pending | 实际应用 tenant/env/source/endpoint 注册，观察范围/写策略审批 |
| 旧库接续 | 两套独立 inspect/verify/adopt 协议；冻结 revision schema、结构/数据摘要、备份/恢复/冻结收据；逐 owner 发布与安全核验；Thor0002 可恢复归档旧 Commerce authority，0003 增加连接器持久表 | 真实历史库 schema/revision/数据清单与实际备份恢复证据；不得盲 stamp |
| 构建与入口 | 两套前端构建、默认独立 Identity/网关、owner Job、独立 Dockerfile/Compose/K8s；真实本地 PostgreSQL/Redis/HTTP 与浏览器验收脚本 | 所有镜像实构/镜像内启动、目标网络/TLS/provider、发布后 readiness/入口与流量切换 |

这不是“六块生产发布全部完成”。最后一列仍依赖明确目标和其真实证据。

## 应用 authority 与前端

Thor Console 只显示 Thor 自有租户/用量/运行/账单事实，移除 Commerce 商家、用户、支付与提现请求。Commerce 管理页在 `/erp/store?tab=shops|users|payments|payouts`，所有请求经 Commerce 自有认证和网关。管理账号无经营/装修权限；专门自营经营账号有自己的 tenant 和 store_access。第二步 Catalog provision 失败时保留已创建 Identity 租户/授权，展示错误与幂等重试，不伪造跨库原子提交。

ERP 仅桌面 Web；买家 Shopfront 可桌面/移动浏览器。`thor/webfront/apps/agent-console` 保留为未挂载的控制面原型，不是现有公开入口：独立 build 并不代表已托管其 SPA 或认证/控制面路由。本轮不将该原型暗中发布成新产品入口。

审计故障不能返回空成功：Catalog/Order 自有不可变事实与业务修改一起提交，Identity 有独立追加式审计，Gateway 只做认证后的 bounded DTO 汇总。Provider payout callback 是准确的 Order 签名验证入口，不经过人类 manager 依赖；其他管理路径仍需要实时人类身份。保持 provider 原始字节与独立 callback secret；没有验证真实 provider 付款或真实公网回调。

## 本地验证证据

以下命令从仓库根运行，Python 为 `.venv-test/bin/python`（3.11），不是系统 Python3.9。

| 命令/检查 | 本轮证据 |
| --- | --- |
| `python scripts/check_application_imports.py --root . --strict` | 0 违规，exit 0 |
| `python scripts/check_application_artifacts.py --root . --strict` | 0 违规，exit 0；不等于镜像内启动 |
| `npm --prefix thor/webfront run build` | client/console exit 0，输出 `thor/platform/static/{desktop,admin}` |
| 独立临时目录的 Thor 锁文件安装与构建 | `npm ci --ignore-scripts`、`npm run typecheck`、`npm run test:boundary`（4 passed）、`npm run route-smoke`（console=6）、`npm run build` 均exit0；在空 node_modules 安装，不删除工作区依赖；输出留在临时隔离项目，未在 Linux runner 执行 |
| `npm --prefix MAPstore/webfront run build` | ERP/Shopfront exit 0，输出 `MAPstore/static/{erp,store}`；既有 Vite native-loader 警告未阻断 |
| 两套 `npm run route-smoke` | Thor console=6、Commerce ERP=12，均 exit 0 |
| 两套 `npm run test:boundary` | Thor **4 passed** / Commerce **20 passed**，无 skip；含异步 configResolved 竞态及 SSR 缓存关闭回归。这是组件行为证据，不替代真实浏览器 |
| `node --test MAPstore/webfront/apps/erp/src/components/OpeningReadinessChecklist.behavior.test.mjs MAPstore/webfront/apps/shopfront/src/components/home.component.behavior.test.mjs` | **6 passed**；共用 SSR harness 原有真实组件/DOM/重试/请求次数断言保持通过 |
| `python -m pytest -o addopts='' -q tests/test_application_artifacts.py tests/test_application_coverage_policy.py tests/test_split_image_artifacts.py tests/test_split_ci_release.py tests/test_split_native_fixture_artifacts.py tests/test_six_block_fixture_config.py tests/test_split_engine_artifacts.py` | **86 passed，1既有 warning，12.54s**；含锁文件/Linux-native/CI错误命令反例，没有放宽 engine purity 断言 |
| `COMMERCE_TEST_POSTGRES_IMAGE=postgres:16 DB_ADOPTION_REVIEW_DOCKER=1 python -m pytest -o addopts='' -q --tb=short thor/tests --cov=thor --cov-report= --cov-fail-under=40` | **1786 passed, 1 skipped，86 warnings，240.48s，源码57.24%（26,174 / 45,724 statements）**，exit0；无 deselection，含新 PG16 行锁竞争、表达式/类型攻击和完整 Thor 旧库接续 |
| 同样环境运行 `MAPstore/tests --cov=MAPstore --cov-fail-under=40` | **1170 passed，8 warnings，297.07s，源码40.52%（18,918 / 46,693 statements）**，无 skip/deselection、exit0；补回原导入导出13/API Key与Webhook18项后的新完整命令，不拼接子集数字 |
| `python -m pytest -o addopts='' -q tests/test_cross_app_schema_ownership.py` | **3 passed**；两套 ORM registry 无交叉注册 |
| `SIX_BLOCK_POSTGRES_IMAGE=postgres:16 python -m pytest -o addopts='' -q tests/test_hard_split_real_services.py tests/test_registered_signal_real_http.py` | **7 passed，3 既有依赖 warnings，38.84s**；真实 PostgreSQL16、Redis8、原生六服务 HTTP、真实 Chrome 管理端冻结/恢复/持久审计与商家/买家入口，跨商家订单过滤/提现分页，无 Mock/ASGI upstream |
| `python -m pytest -o addopts='' -q tests/test_six_block_fixture_config.py` | **2 passed**；原生 PostgreSQL 目录按明确的 `SIX_BLOCK_PG_BIN` 传入，未启动服务 |
| `docker build --progress=plain -f thor/Dockerfile.platform -t thor:six-block-20260928 .` | 最新重试仍在获取 Docker Hub `python:3.12-slim` anonymous token 时 EOF；未形成镜像成功证据 |

首次本地 PostgreSQL15 real HTTP 验证为 3 passed。随后 macOS SHMMNI 被孤立 bootstrap 段占满，新的 initdb 被阻断；未删除不明 IPC 段或修改系统内核设置。`SIX_BLOCK_POSTGRES_IMAGE=postgres:16` 是显式选择本机已缓存的真实生产-major数据库容器（`--pull=never`、随机容器名、随机 loopback 端口），不是静默降级或 fake 数据库。只停止此脚本创建的隔离实例，不触及用户服务。原生模式的二进制位置可通过 `SIX_BLOCK_PG_BIN` 提供，CI 不依赖本机 Homebrew 前缀。

Signals 真实验证包括：实际 ERP HTTP 写 price.changed → 实际 Redis 发布 outbox → 已注册 Thor HTTP 分页拉取 → PostgreSQL observation/checkpoint → 新 engine/bridge 重启零新增 → 清游标重放不重复 → Outcome 重试同收据、变化409、通用 internal token401、未注册应用拒绝。它不证明模型推理、所有业务 connector、生产 Kafka 或全体系 RSI 已经验收。

Identity 和 Gateway 未配置真实 SMTP 的 local fixture `/readyz` 返回503，四业务 owner ready200。此门禁保持原样，没有 fake SMTP、放宽生产模式或伪造 business/provider 数据来取得通过。

### CI 与测试归属收口

独立镜像依赖/COPY 闭包和裁剪源码目录中的 migration/identity/SellerShop CLI 已核验；这仍不等于 Docker 镜像实构/启动。CI owner jobs 提供真实 PostgreSQL16 native binary（`APP_TEST_PG_BIN`）、独立 Docker policy/物理库测试；HTTP job 提供 PostgreSQL15/Redis、当前静态构建和真实 Chrome。GitHub Actions 未实际运行，不宣称线上 CI green。

保留源码覆盖率 40% 发布门禁，`.coveragerc` 只省略测试代码本身；不排除 runtime、engine、脚本或迁移。历史纯 owner 回归分别归入 `thor/tests/runtime_regression/`、`thor/tests/intelligence_regression/` 与 `MAPstore/tests/business_regression/`，不导入混合 legacy conftest；Thor 使用两个、Commerce 使用四个独立物理 SQLite 文件和各自 metadata。历史 migration 用例仍校验原冻结归档，不改写 DDL。

智能训练/数据集/控制面迁移后 **606 passed**，运行时子集 **978 passed, 1 skipped**，原断言保留。唯一 SQLite skip 是原有行锁竞争用例；新增默认执行的 PG16 wrapper 复用其三方 barrier/超时/全部断言，**1 passed, 0 skipped**，不能用 SQLite 冒充 PostgreSQL 竞争验证。该 fixture 只创建竞争所需的真实 Thor 表/约束，不声称验证了完整迁移或生产权限。

旧集下界 Commerce **845 passed/34.89%**；恢复业务回归后的完整首轮 **1139 passed/39.37%**，均因源码门禁exit1。导入导出13项与 API Key/Webhook18项从 legacy 原位置移动而非重复复制，保留安全断言；其中 mock storage/catalog/HTTP 是明确单元 fixture，不代表真实外部供应商。最终新完整命令 **1170 passed/40.52%，exit0**，不排除旧库 adoption、物理权限或数据安全用例。

Thor 首轮 **1742 passed, 1 skipped, 1 failed, 38 errors/56.72%** 的失败来自 Docker adoption fixture 把 initdb 临时 Unix server 当作发布 TCP 就绪；两个 owner 的 fixture 已修查真实 TCP。修复后完整重跑 **1786 passed, 1 skipped/57.24%，exit0**；旧失败不能抹去或计作通过。唯一 SQLite skip 保留且已有默认执行的真实 PG wrapper 补证据。

两份独立 adoption helper 保持 byte-identical，但各自打包；installed/catalog SQL 不送 planner，对已验证的冻结期望表达式只使用 builtin typed record。native enum 在 cache/declarations/cast 前按 namespace/name/kind/ordered labels 核验，漂移不扫描数据或生成证书。两 owner 真实 PG16 定向组 **143 passed**（9个 native-specific 场景不在该定向命令中）；最后完整 owner 命令不排除这些用例。7个合法冻结契约完成实际 dump→restore→verify→adopt，攻击函数/未知 base或domain替换也纳入回归。

前端行为门禁纳入独立 frontend matrix 和单独 Frontend CI，先执行对应 owner 的类型/路由/`test:boundary` 门禁再 build/publish。批量执行暴露的 Vite 8 浏览器预构建后台写入与缓存清理竞态，以 SSR-only 测试配置修复。由于 `configResolved` 并行执行，不能依赖 post hook 抢先修改：Vite8 在完整 resolveConfig 返回后、environment 构造前禁用；Vite5 在其 optimizer 初始化前的 configureServer 禁用。异步反例保留 caller hooks/真实 SSR 加载/私有 cache 清理，没有通过 sleep 或吞 rejection 掩盖错误；页面源码、真实 DOM 操作和原业务断言保留，生产 Vite 配置未改。

发布审查修正：Thor 补提交完整 owner 锁文件（包含 Linux 原生依赖/registry integrity）；两套 CI 均以 owner 锁文件执行 `npm ci --ignore-scripts`。前端发布契约验证真实的无条件 npm 命令、工作目录与顺序，反例覆盖 comment/echo/here-doc/wrong-directory/after-build。npm audit 对 Thor 现有 Vite5/esbuild 开发依赖仍报告2个漏洞（1 moderate、1 high）；修复需要另做主版本兼容升级，不用 `npm audit fix --force` 暗改现有前端架构，也不宣称依赖审计 green。

修复后的独立定向复审未发现新增未修 P0/P1/P2；锁文件4个workspace、Linux-native版本/integrity及两套CI安装/测试顺序核对通过，12个定向反例通过。此复审仅针对发布补丁，不替代全产品安全审计、Linux CI或真实目标部署。

### Git 提交前复核

用户授权 push 后，新执行上述86项构件/CI/purity检查，加schema ownership、import checker及环境契约，共 **96 passed，3 warnings，10.71s**；严格import/artifact均0，两套前端boundary再次 **4/20 passed**，`git diff --check`通过。没有重复声称本次重跑了两套完整owner回归或真实生产发布；完整owner/真实服务证据来自同日上一阶段记录。远端fetch后，提交前main与origin/main无领先/落后。

全量暂存的 `git diff --cached --check` 另发现2处新文件末尾空行（此前未暂存检查未覆盖它们）；已仅移除空行，复核通过，相关Commerce ORM/Agent连接器测试 **9 passed，1 warning**。README随同代码暂存，没有提交真实env/私钥/node_modules/venv。

Engine差异仅一条 `thor_platform.config`→`thor.core.config` 导入和两条历史pack文档引用迁址；提交用现有 `[engine-change]` 标识显式申报这些变更，不扩大purity断言/allowlist。待交付文件凭据签名扫描的5处匹配经核对均为原已提交测试常量/官方AWS示例；无新增生产凭据文件或超25MiB文件纳入本轮。

## 真实迁移/切流顺序

1. 明确目标环境、各 owner 连接配置文件、数据库角色、现有 revision/表归属与 ingress/LB。配置文件只在本地读取，不把密钥贴到对话或收据。
2. 对源和目标备份，实际恢复到隔离实例核对；冻结两端写入，产生真实 backup/restore/freeze 收据。不能创建虚假的收据凑门禁。
3. 分别运行 Thor/Commerce adoption `inspect`，人工对账 manifest，再 `verify` 和 `adopt`。只接受明确支持的历史 schema；混合物理库需按 approved owner 数据分离后核验，未知 revision 不允许推测。
4. 先跑 Identity `inspect`，将输出的源与 manifest 指纹回填显式 scope manifest，再 `copy` dry run、`copy --apply`、`verify`。OAuth/禁用账号/member 对账，Commerce admin 使用显式 allowlist，旧 token/session 不复制。
5. 跑 SellerShop 独立 `inspect/copy/verify`，Identity 中 tenant kind 必须匹配；保存历史 ID、金额、状态、slug 和 timestamps；冲突不覆盖。完成源/目标业务行核对后才允许 Thor0002 归档。
6. 逐 owner upgrade/hardening/verify：Catalog/Order0002，Support/ERP0001，Identity0002，Thor0003。发布运行角色必须 non-super/non-bypass/no-owner，audit SELECT+INSERT-only；不授 broad ALL 权限覆盖硬化。
7. 构建并检查所有 app 镜像，无跨应用源码/秘密；部署自己的数据库/Redis/Identity/API/Worker/网关和已注册连接器。实际配置 SMTP、S3、TLS、provider secret。Schema Job、readiness、owner RPC、human/manager/operator/tenant 隔离全部通过后，才启动流量切换。
8. 在真实入口重复登录、主对话创建/流/取消/委派、Commerce 买家流程/桌面 ERP 管理及 Outcome 重启/重试；记录镜像 digest、版本、迁移收据和请求关联 ID。模型/API 凭据缺失不能用假 provider 证明主对话结果。
9. 切流前保留旧入口、只读源和经验证的备份；只在明确的入口/LB上切换。出现 P0/P1 则停止流量切换，按已批准备份/数据写入边界恢复。不可用丢审计/丢追加历史的 downgrade 作为 rollback。

### 运维入口

命令说明使用 `--help`，实际 URL 从目标环境保密配置读取：

```bash
python -m MAPstore.identity.migrate --help
python -m MAPstore.scripts.migrate_seller_shops --help
python -m MAPstore.scripts.commerce_adopt --help
python -m thor.scripts.adopt_database --help
python -m MAPstore.scripts.commerce_release --help
```

Identity/Seller CLI 使用显式 source/target/identity URL 与 manifest；只读源事务与连接后 cluster+database OID/SQLite inode 检查避免 hostname/socket/symlink 别名误认两个库。Migration role 必须有读取两端 PostgreSQL `pg_control_system()` 的权限；无法取得标识就拒绝迁移。Thor adoption 专用 `THOR_ADOPTION_DATABASE_ADMIN_URL`，Commerce 只提供 `COMMERCE_MIGRATION_DOMAIN` 和该 owner `*_DATABASE_ADMIN_URL`，不带 runtime/跨 owner URL。

## 仍未获得的外部输入

- 真实预发/生产部署入口、目标集群/namespace、现有连接与凭据文件位置；用户回答“可以”不是这些参数。
- 真实历史 identity/SellerShop/owner 数据库、租户类型与管理员选择、备份/恢复/冻结收据。
- 基础镜像 registry 网络恢复，或用户明确批准的可达等价镜像源；不会擅自更改系统网络/registry。
- 真实 SMTP、对象数据/ACL、域名/TLS、模型和支付/物流 provider 的目标配置与授权。

继续可以完成本地工程和验证，但未知生产对象不能被代替、推测或改动。
