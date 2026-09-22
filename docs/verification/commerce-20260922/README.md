# Commerce 修复与回归（2026-09-22）

本记录替代历史 `/tmp` 截图或日志作为本轮修复的验证入口。历史报告保留其当时语境，不代表当前源码通过或生产已上线。

## 范围

- 买家购物车下单原样回传服务端报价快照；缺失快照、篡改金额、不完整费用仍拒绝下单。请求类型约束要求快照，结算按钮检查快照与报价 ID 一致。
- 恢复平台 Commerce 管理鉴权代理，业务仍由各独立服务执行；修复 ERP 审计传输中放错位置的元数据初始化。
- 补全 Commerce Compose 入口、身份服务依赖和按所有者划分的数据库初始化门禁；修正 Kubernetes 跨 namespace 身份寻址和 Catalog 路由。
- 修复测试路径、数据库依赖签名及过时验收契约，声明前端测试依赖并锁定安装版本，将新回归纳入验收入口。

## 证据与复现

本轮 14 个后端测试文件合计 **166 个不同测试通过**；前端统一入口 **68/68 组通过**（63 组组件/契约、2 组类型检查、3 组构建/产物校验）。后端分批执行，不是一次全仓库测试；包括最后新增的 1 项门禁测试，重复复验不计入 166。最终 collection 确认这 14 个文件共有 166 项。

| 验证范围 | 结果 | 证据 |
| --- | --- | --- |
| Discovery、迁移快照、Commerce 边界 | 43 passed | 下方第一条后端命令；会话运行结果，无 XML |
| 发布门禁、严格报价、退款、店面发布 | 初轮 57 passed，最终增加 1 项并复验 2 项通过，合计 58 项 | 下方第二条后端命令；初轮会话运行结果，无 XML；最终门禁测试见 [final-gate.xml](final-gate.xml) |
| 管理路由、权限、审计、支付通道 | 19 passed | [platform-payment.xml](platform-payment.xml) |
| 购物车快照、支付选路、回调收据、ERP 独立性 | 19 passed | [checkout-boundary.xml](checkout-boundary.xml) |
| Compose/Kubernetes 配置和脚本入口 | 27 passed | [deployment.xml](deployment.xml) |
| 购物车快照的支付金额一致性补充复验 | 1 passed（已包含在上述 19 项，不重复计数） | [cart-snapshot.xml](cart-snapshot.xml) |
| 前端统一回归 | 68/68 passed，未执行项为空 | [frontend.json](frontend.json)、[完整输出](frontend-run.txt) |
| CheckoutPage 实际组件提交行为 | 8/8 passed | [组件输出](frontend-checkout-snapshot.txt)；属于组件测试，不是线上浏览器验收 |
| shared/ERP/Shopfront 类型检查 | 全部通过 | [类型检查输出](frontend-all-typechecks.txt) |
| canonical Shopfront 构建及生产 mock 禁用 | 通过，扫描 118 个文件 | [构建输出](frontend-canonical-build.txt)、[快照产物断言](frontend-canonical-snapshot.txt) |
| Alembic revision 静态检查 | 205 个迁移、唯一 head 0213，无重复 | `.venv-test/bin/python thor/scripts/check_alembic_revisions.py` |

`frontend-before.json` 保留修复过程中的失败记录，最终结论以 `frontend.json` 为准。JSON/XML 和 `.txt` 均来自实际执行；Python 依赖弃用提示和 Vite 的 `__dirname` 前瞻提示仍存在，不宣称“零警告”。

```bash
npm --prefix MAPstore/webfront ci --ignore-scripts
npm --prefix MAPstore/webfront run typecheck
commerce_verify_dir="$(mktemp -d)"
npm --prefix MAPstore/webfront run verify:development -- --build-dir "$commerce_verify_dir/build" --output "$commerce_verify_dir/frontend.json"
.venv-test/bin/python thor/scripts/check_alembic_revisions.py
```

前端证据输出文件必须尚不存在，避免覆盖旧结果；上面的新临时目录用于复验输出，本轮已保存的证据仍在仓库内。准确的安装/构建过程和文件清单见 [frontend-notes.md](frontend-notes.md)。

后端使用 `.venv-test/bin/python -m pytest -c thor/pytest.ini -o addopts='' -q`；各 XML 的 testcase 列出实际执行的测试，支付提供商在测试内显式隔离，不发生真实扣款或退款。

```bash
.venv-test/bin/python -m pytest -c thor/pytest.ini -o addopts='' -q backend/tests/test_shop_discovery_contract.py backend/tests/test_t12_quote_snapshot_contract.py backend/tests/test_mapstore_boundary.py --tb=short --show-capture=no
.venv-test/bin/python -m pytest -c thor/pytest.ini -o addopts='' -q backend/tests/test_shop_release_gate.py backend/tests/test_t12_strict_quote_gate.py backend/tests/test_refund_money_safety.py backend/tests/test_storefront_publishing.py --tb=short --show-capture=no
.venv-test/bin/python -m pytest -c thor/pytest.ini -o addopts='' -q backend/tests/test_platform_commerce_contract.py backend/tests/test_payment_channels.py --tb=short --show-capture=no
.venv-test/bin/python -m pytest -c thor/pytest.ini -o addopts='' -q backend/tests/test_shop_checkout_snapshot_contract.py backend/tests/test_payment_routing.py backend/tests/test_stripe_webhook_receipts.py backend/tests/test_shop_erp_standalone_boundary.py --tb=short --show-capture=no
.venv-test/bin/python -m pytest -c thor/pytest.ini -o addopts='' -q backend/tests/test_shop_deployment_contract.py --tb=short --show-capture=no
```

`MAPstore/static/store` 已由正常构建更新，旧指纹资源被新文件替换，历史产物可从 Git 恢复；不是仅修源码而让镜像继续复制旧结算代码。ERP 静态产物未改动（构建在临时目录验证）。依赖修复通过并行任务独立处理，主任务统一复核配置、业务断言和上述结果。

## 验证边界

- 本机 Docker daemon 不可用，不能将配置解析和静态契约测试算作镜像构建、容器启动或真实集群验证。
- 没有执行生产部署、生产迁移、真实支付/物流或真实提供商回调。完整发布脚本仍要求目标入口、凭据和端到端交付证据；不会用单测结果替代。
- Commerce-only 不启动 Agent worker，但仍依赖平台身份数据库和分析仓库；相关连接必须真实配置，不回落到假服务或共享业务数据库。
- ERP 仍为桌面 Web；买家 Shopfront 的移动浏览器支持边界不变。
