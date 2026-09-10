# SKU 与真实上货、售卖链路验收（2026-09-08）

本次验证商户能否通过正式服务创建商品、上传图片、建立 SKU、管理库存、上架并让买家购买准确规格。现有 16 件生成示意商品不能充当商业 SKU 真实性证据；测试商品只存在隔离测试数据库/浏览器中，没有发布到公网货架。支付及物流继续使用已配置的测试环境。

## 已修复的工程问题

- ERP 图册通过租户限定的内部接口接入 Catalog 商品详情；首张上传图片同步成为商品主图。SKU 图上传按准确 SKU ID 查询，移除前 500 商品扫描限制。
- 前台优先显示所选 SKU 图片，包括图片已位于图册中的情况；不同规格维度可以独立选择，不存在/重复的组合禁止购买，不替换买家选项。主购买区、悬浮栏、购物车使用同一 SKU、图片和价格。所有 SKU 停用后不回退到 SPU 库存；定义了规格但未建 SKU 的商品也不能无规格购买。
- 单行 SKU 与矩阵校验一致：编码唯一、组合唯一、维度完整、字段类型正确。更新使用部分字段语义，不清空未提交的图片和规格；SKU 库存改用流水调整入口，表单明确要求目标 SKU。
- ERP 新建商品默认 Stripe，表单可选择收款渠道，编辑保留已有值；此前隐式使用 Waffo 且无配置入口会导致上架后无法结账。新建界面默认保存草稿。
- Catalog 下单同时减少可售 `stock` 并增加 `reserved_stock`，取消恢复，发货消费预留而不二次扣可售库存。换货库存交换保持相同语义。
- ERP 区分实物 `qty` 与锁定 `locked_qty`。订单事件按 Catalog 当前权威状态投影，保留其他仓库分配，拒绝覆盖未确认的 ERP 库存流水；发货减少实物并解除锁定。延迟/重复消息不二次扣减，冲突保留重试。
- 删除商品、批量删除与删除 SKU 检查预留和未完成订单。Catalog 商品锁覆盖下单到订单提交前的窗口；Order 不可用则禁止删除。订单详情返回商品/SKU ID 与下单快照。
- 实际浏览器发现 ERP 构建含两份 React，导致 Hooks 白屏；商城和 ERP 的 Vite 配置显式去重 React/react-dom，实际渲染验收通过。

## 验证证据与边界

1. 服务回归：`test_sku_commerce_flow.py test_shop_variants.py test_erp_api.py test_erp_inventory_client.py test_stock_sync.py test_order_operation_invariants.py`，**113 passed**。随后补齐删除锁保护，针对最终代码执行 SKU、删除、发货、库存交换、拆合单测试：**12 passed**（与前项有重叠，不相加）。
2. 完整流程测试使用真实服务路由、内部 DTO、租户认证和按服务分离的数据库，验证创建草稿→上传图册→建立 Red/S、Blue/M SKU→上传规格图→部分更新价格→上架→入库→购买 Blue/M 两件→订单快照→双方库存预留→取消恢复；另测发货、幂等重试、延迟事件、禁用全部 SKU、跨租户图片访问和删除保护。图片存储与 Stripe 适配器为测试替身，不能据此声称本轮完成真实收款或供应商履约。
3. 隔离 PostgreSQL：20 个并发请求争抢 5 件库存恰好成功 5 个；12 次相同幂等请求只预留 1 件；取消恢复、消费预留不二次扣减均通过。测试创建独立 schema，结束后清理。
4. ERP/商城 typecheck、正式构建、SKU 矩阵/选择、购物车复核、购买入口与生产资源检查通过。
5. 隔离 Chrome 运行正式构建：验证多维稀疏组合禁买、所选规格主图优先、切换深链接恢复、购物车保存准确 SKU/2700 分价格/图片、390px 无横向溢出；ERP 新建表单提交 `payment_provider=stripe` 和 `active=false`，页面异常 0。浏览器 API 样本明确仅用于交互测试。

命令：

```sh
PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest backend/tests/test_sku_commerce_flow.py backend/tests/test_shop_variants.py backend/tests/test_erp_api.py backend/tests/test_erp_inventory_client.py backend/tests/test_stock_sync.py backend/tests/test_order_operation_invariants.py -o addopts='' -q
COMMERCE_RECEIPT_TEST_URL=<隔离PostgreSQL> PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest backend/tests/test_sku_stock_pg.py backend/tests/test_sku_commerce_flow.py backend/tests/test_order_operation_invariants.py backend/tests/test_erp_api.py -k 'sku or delete or batch or replace or split or merge or reship' -o addopts='' -q
npm --prefix MAPstore/webfront/apps/erp run build
npm --prefix MAPstore/webfront/apps/shopfront run typecheck
npm --prefix MAPstore/webfront/apps/shopfront run build
npm --prefix MAPstore/webfront/apps/erp run verify:sku-matrix
node --experimental-strip-types MAPstore/webfront/apps/shopfront/src/lib/variant-selection.contract.mjs
npm --prefix MAPstore/webfront/apps/shopfront run verify:cart-review
npm --prefix MAPstore/webfront/apps/shopfront run verify:purchase-path-ui
npm --prefix MAPstore/webfront/apps/shopfront run verify:production-assets
```

证据：[服务回归](evidence/20260908-sku-commerce/backend-regression.log)、[最终门禁](evidence/20260908-sku-commerce/final-gates.log)、[PostgreSQL](evidence/20260908-sku-commerce/postgres.log)、[商城交互](evidence/20260908-sku-commerce/store-browser.log)、[商户交互](evidence/20260908-sku-commerce/merchant-browser.log)、[桌面规格截图](evidence/20260908-sku-commerce/sku-desktop.png)、[手机规格截图](evidence/20260908-sku-commerce/sku-mobile.png)、[商户创建截图](evidence/20260908-sku-commerce/merchant-create.png)。

## 生产发布

已部署并完成公网验证。最终源文件清单指纹 `de51d019`，压缩包 SHA-256 `9fd53028a57fae7020e49b1e129c8e66d72ec787994fc0ed1bc3d8c34d6c2c21`。运行时文件清单见 [manifest](evidence/20260908-sku-commerce/release-manifest.json)。仅变更 Catalog、Order、ERP 及 API 承载的 ERP 静态资源。

发布前生产审计：订单 cancelled=5、refunded=5，无未完成订单；16 个 SKU 的预留合计 0，可售合计 1038，无须回填历史预留。ERP 当前 2 个仓库库存行，实物合计 87、锁定 0。已有测试运单保留 booking_succeeded；无待同步 Catalog 库存流水，本轮不调用物流商发货。

备份在 VPS `/opt/map/backups/20260908-sku-commerce/`，目录权限 0700、文件 0600：Catalog 156451 字节、Order 177344 字节、ERP 384651 字节，均为 `pg_dump -Fc`，并保留 `compose-before.yml`。没有本轮业务数据迁移。

回滚使用该目录 `compose-before.yml` 覆盖默认 override，并仅重建上述四个服务；旧镜像保留。库存语义变更后如产生新订单，回滚前须暂停新结账并核对未完成订单及预留，不能无条件退回缺少预留记账的旧 Catalog。

生产运行镜像：

| 服务 | 镜像 | SHA-256 |
| --- | --- | --- |
| Catalog | `map-catalog:sku-commerce-de51d019` | `835c633f034555fdde8a7d71c267e35a3caf5aa6a7e7ed9705d84e788e6be1d8` |
| Order | `map-order:sku-commerce-de51d019` | `295015eac982014a79fbdf41270fabbd50c80adcb219b50632d4e9caec9fd8e3` |
| ERP | `map-erp:sku-commerce-de51d019` | `7e3825494bf76fe9f97e7fe37c90184ad196b81af4ebe2631d7268aa7fd88edf` |
| API | `map-api:sku-commerce-de51d019` | `d980544c5f2e608e7f3ae65db12c3a07aa5a35729818c81e248a99f13f71b3c8` |

部署配置副本：[Compose](compose.sku-commerce-de51d019.yml)，[生产检查记录](evidence/20260908-sku-commerce/production-checks.json)。实际 ERP→Catalog 精确 SKU 查询、错误租户 404、Catalog→ERP 图册及 Order 删除保护 RPC 均通过；三份备份均通过 `pg_restore -l` 可读性检查。

Compose：VPS `/opt/map/releases/compose.sku-commerce-de51d019.yml`，已同步默认 override。镜像预检验证 95 个不同运行文件（跨镜像重复文件另计），并核对运行中 API 的 29 个 ERP 静态文件与清单完全一致。

生产核验额外发现并修正两项部署问题：ERP 缺少对象存储配置，错误连接 localhost；旧 ERP 宿主目录挂载覆盖新镜像。现在 ERP 显式接收既有私有环境文件中的 S3 配置，API 的只读挂载固定到本次发布目录。未向聊天或发布清单输出凭据。

```sh
docker compose -f docker-compose.yml -f releases/compose.sku-commerce-de51d019.yml config --quiet
docker compose -f docker-compose.yml -f releases/compose.sku-commerce-de51d019.yml up -d --no-deps --no-build --wait --wait-timeout 60 shop-order shop-erp
docker compose -f docker-compose.yml -f releases/compose.sku-commerce-de51d019.yml up -d --no-deps --no-build --wait --wait-timeout 60 shop-catalog api
# 补齐存储配置与固定资源挂载后，仅再创建 ERP/API，同样健康门禁通过。
```

公网验证：16 个商品的详情图册均返回，名称/价格/库存/币种/全部 SKU 与发布前一致，商品页面显示准确 SKU；真实 ERP 登录入口正常，无 React 运行异常。[公网证据](evidence/20260908-sku-commerce/public-checks.log)、[生产商品页](evidence/20260908-sku-commerce/public-product.png)、[生产 ERP 登录](evidence/20260908-sku-commerce/public-erp-login.png)。

真实对象存储检查：在 ERP 运行容器内调用正式 `_put_image` 上传 68 字节 PNG，MinIO 读回与 `https://shop.metaflowing.com/v1/erp/images/...` 公网读回逐字节一致；随后删除临时对象，未建立商品行。[可复现探针](evidence/20260908-sku-commerce/storage-probe.py)，应只在已配置的 ERP 容器内运行。该探针会短暂写入并删除一个随机图片对象。

## 当前经营边界

这些证据证明工程流程的可执行性，不证明现有示意图、型号、库存数是供应商确认的真实资料。商户可以从后台录入真实商品及 SKU；当前 16 件生成示意商品仍需正式货品资料替换/核验。真实支付渠道和物流账号启用、实际货品及商业履约条件不能由测试成功替代。本轮未伪造真实交易、发货或商品资料，也没有把沙盒切换到真实收款。
