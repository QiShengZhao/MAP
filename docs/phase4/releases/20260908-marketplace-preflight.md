# Marketplace 发布与沙盒交易验收 — 2026-09-08

状态：**已部署至生产域名；支付/物流保持 test/sandbox，未启用真实收款或真实履约。**

入口：[MAP Shop](https://shop.metaflowing.com/store/)。本文替代发布前的 BLOCKED 状态；保留真实验证边界，不将沙盒预报当成实际揽收。用户已授权直接沙盒联调并亲自完成 Stripe 支付。

## 本次交付

- Marketplace 分类导航、商品货架、商家目录、全商城搜索、币种/库存/评分筛选、精确 SKU 报价关联、分卖家/币种购物车与结账前实时核验已发布。
- 现网公开 16 件原有商品及 1 家自营店；未编造第三方商家、评分、折扣或同款审核关联。没有跨店合并支付。
- Gateway 增加全商城转发，修复 Platform 商家登记读取的 RLS 服务上下文。
- Catalog 搜索、公开 RLS、主档/报价表及运行时权限在独立 `shop_catalog` 物理库完成限定迁移。搜索 `q=keyboard` 的原 500 已消除。
- 商品按目的国显示价格时，Catalog 直接读取自己的市场价格表，Order 继续提供配送分区/税规；修复缺少 Catalog 自调用配置导致的 503；补齐镜像中税额展示所需的纯计算模块 `shop_tax.py`，消除该分支后续的模块缺失 500。
- 评价使用 Order 验证购买行中的卖家归属，修复审核后评分仍为 0。买家跨店个人评价读取严格按 JWT 用户过滤，临时 RLS 服务读取上下文在查询后恢复。迁移前现网评价为 0 条，无历史数据改写。
- Stripe 新版退款事件缺少内嵌退款列表时按真实 Charge 分页回查；支持成功的 `refund.created` / `refund.updated`，核对金额、币种、付款归属和累计退款额。原签名负载与哈希不改写。
- YunExpress 修正面单 GET、签名/Token 时序、只读请求有限重试、官方 PDF 存储白名单与真实轨迹结构。显式沙盒批次允许测试订单建单，禁止物理交接。
- 只切换 `api`、`shop-catalog`、`shop-order`、`shop-erp`。未发布 Agent、worker、scheduler 或 ERP 前端的新改动；Support 保留原运行版本。

## 已运行镜像

| 服务 | 镜像 | 镜像 SHA-256 |
|---|---|---|
| Gateway | `map-api:marketplace-750fb10a` | `768f4e92744b75f2abf5127af45ab7d0ecd52c3c3abeefcfe398d7a3471eae7b` |
| Catalog | `map-shop-catalog:marketplace-eb5e0046` | `41b6a161e489dd8bd382adefc46714263a490a26d2e7a65bf00691b2f1d093df` |
| Order | `map-shop-order:marketplace-5787dca7` | `8fb42bb6e5a7a20dfd6fec530829ac45042c72c3f9f5925fe02988d0d0da924c` |
| ERP | `map-shop-erp:sandbox-57e38f98` | `79f825a944875b1b2c93b6bb5919b4dea5ccccf96585c2306f7c54682d733325` |

Catalog 初始快照 `8e6afdfc266d92ec22c53b33f6729f3b90998b20`，源代码基线 `9521286`，携带 210 文件 SHA 清单；构建制品位于 `/opt/map/releases/marketplace-8e6afdfc/`。后续 Order、ERP、Gateway 在旧镜像上叠加范围明确的电商文件。
最终定价/评价叠加制品 `/opt/map/releases/commerce-fix-5787dca7/` 携带源码、测试、README 与 manifest，归档 SHA-256 为 `5787dca7f800acbd6c81f3659802c104034a7ce231886d9c4770251a762cf158`，本机/服务器一致。
税额模块最终叠加制品 `/opt/map/releases/catalog-tax-eb5e0046/`，归档 SHA-256 `eb5e004642fd15d269b9ad7ac1cd743dbe76b7d115f7ea0a69ae05730f1d5c70`，本机与服务器一致，镜像构建中实际导入税额模块及 Catalog 应用成功。
隔离构建目录的快照 commit 不等于用户原工作区已提交或推送；本次未批量提交工作区已有改动。

## 实际部署与迁移命令

服务器目录 `/opt/map`。以下为实际分步执行的检查和发布命令，并非声称一个完整 gate shell 已一次性跑完。

```bash
docker compose -f docker-compose.yml -f releases/compose.marketplace-20260908.yml config --quiet
docker compose -f docker-compose.yml -f releases/compose.marketplace-20260908.yml up -d --no-deps --no-build api
docker compose -f docker-compose.yml -f releases/compose.marketplace-20260908.yml up -d --no-deps --no-build shop-catalog shop-erp shop-order
# 定价/评价修复通过回归后再次更新 Catalog/Order
docker compose -f docker-compose.yml -f releases/compose.marketplace-20260908.yml up -d --no-deps --no-build shop-order shop-catalog
```

同一 overlay 已同步 `/opt/map/docker-compose.override.yml`，并通过默认 Compose 配置检查，避免日后直接 `docker compose up` 使用旧镜像。
受控迁移 runner `/opt/map/releases/catalog-migration-20260908/run.py` 从明确的 Catalog DB 容器配置在进程内构造管理员 DSN，不输出凭据；执行 `catalog_search_schema.apply_upgrade`、`public_catalog.apply_upgrade` 和与 `0189` 一致的主档/报价建表及 RLS/授权。事务锁等待 5 秒、语句超时 60 秒，验证搜索结构、公开策略、FORCE RLS 与 `catalog_runtime` 表权限。运行时用户验证为 NOSUPERUSER/NOBYPASSRLS。

```bash
docker inspect map-shop-catalog-db-1 |
  docker run --rm -i --network map_default \
  -v /opt/map/releases/catalog-migration-20260908:/release:ro \
  map-shop-catalog:marketplace-8e6afdfc python /release/run.py
```

输出 `search_and_public_policies_verified=true, offer_tables_verified=true`。Catalog 镜像不带 Alembic，因此 runner 直接运行该限定 DDL；没有对任一业务库执行全局 Alembic head，也没有迁移 Agent 库。

## 同一订单的真实沙盒证据

[部署后采集文件](commerce-e2e-postdeploy-20260908.json)，schema `map.commerce-delivery-e2e.v2`，mode `sandbox`，`mock_used=false`，result `passed`。
文件 SHA-256：`3fa0585446c6add7043a456eeb1ec659bc3c71f992ef62d16c60307d3692eab5`。采集器实际读取 Order/ERP 回执与 Stripe/云途，不仅校验文件中的布尔值。证据文件 0600，不含密钥、收件地址或完整供应商负载。

| 事实 | 实际回执 |
|---|---|
| 测试订单 | `052e8bb3-a057-4449-82eb-9877de4a2bfe` / `SHOP-417A34E6FFC7655D21E9` |
| 金额 | USD 65.51：商品 46.20，运费 19.31 |
| 支付 | `pi_3UDFkKCHi1RTOlmC07tzJfZY`，Stripe test 已支付 |
| 验签/重投 | `evt_1UDFkLCHi1RTOlmCywWnqM9l`，processed，2 次投递、1 次重复、0 次哈希差异 |
| 运单 | 同单 S1002 / `YT2625123500101432`，ERP accepted receipt |
| 面单 | 真正 PDF 54,624 字节；SHA-256 `df25119128dca4eead9316b4e3a2456a788f1d8c4fe4ee5f3c35106cbe1b4530` |
| 轨迹 | `ORDER_CREATION`，2026-09-08T03:43:47Z，Shipment information received |
| 全额退款 | `re_3UDFkKCHi1RTOlmC0zY4fduO`，succeeded 6551 cents；Order refunded，库存回补 |
| 退款验签 | `evt_3UDFkKCHi1RTOlmC0rEDvUeq` / refund.created，processed、无哈希差异，关联不可变退款回执 |
| 公网修复复验 | `evt_3UDFkKCHi1RTOlmC0eLo7onT` / refund.updated，经原公网 webhook 处理成功、无哈希差异，没有再次退款 |

付款通过公网创建 Checkout，由用户点击最后支付按钮。初次 ERP 沙盒建单使用受控 owner 维护进程和实际 RPC/供应商接口；不能表述成 ERP 浏览器发货全流程。物流验证止于真实沙盒预报，无实际揽收、交接或寄件。
`charge.refunded` 原事件在候选入口曾产生 1 次负载哈希差异，审计计数完整保留；修复后原端点再投已 processed（delivery 4 / duplicate 3 / mismatch 1），验收不使用这个有差异的事件冒充无差异证据。

临时 Stripe webhook 已删除，原 webhook 已订阅 refund.created/refund.updated；临时 Caddy 路由、canary 容器、秘密 env 文件已清理。原 Caddy 配置恢复并 validate/reload 成功。测试承运商 `yunexpress-sandbox-e2e` 保持禁用且 sandbox_only，不能参与自动路由。

## 验证

以下测试集有重叠，不能相加成单次总数。最终相关用例均通过；仅存在依赖弃用警告。

- 发布必要契约/支付路由/边界/门禁：52 passed，日志 `/private/tmp/map-release-required-tests.log`。
- 退款读取、webhook、owner/provider 证据和标准化：60 passed，`/private/tmp/map-stripe-refund-v2-tests.log`。
- owner 证据与真实隔离 PostgreSQL：35 passed，`/private/tmp/map-receipt-final-pg-tests.log`。
- 云途与沙盒批次：52 passed，`/private/tmp/map-logistics-final-tests.log`。
- 最终商品定价、评价与分库边界：52 passed，`/private/tmp/map-catalog-pricing-reviews-tests.log`。首次运行暴露两项评价失败，修复卖家归属后全部通过。
- 新增买家评价 PostgreSQL 测试：1 passed，`/private/tmp/map-buyer-review-scope-pg.log`；验证其他用户不可见、RLS 状态恢复、跨租户写入拒绝。
- 前端类型、生产构建和相关七项购买/资产/卖家/购物车门禁已在构建阶段通过；部署前 Catalog manifest 与已验证前端源码一致。最终变动仅涉及服务端。
- 最终镜像/部署边界回归：27 passed，`/private/tmp/map-final-packaging-tests.log`。
- 候选 Catalog/Order 镜像在无网络临时容器导入成功；四个更新服务均 healthy。
- 公网 `/readyz`、`/store/` 及 5 个直接引用 JS/CSS、商家目录、全商城目录、单店/全商城 `q=keyboard`、有货价格排序、最低评分过滤均 200。当前没有已发布评价，评分筛选 0 件是实际数据。
- 独立 Chrome 浏览器已验证生产首页分类/商品图/导航，无页面异常或本站 5xx。商品、购物车、结账与移动端也已通过，详见文末。

关键新增回归命令：

```bash
PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest \
  backend/tests/test_shop_catalog.py backend/tests/test_db_boundaries.py -o addopts='' -q
COMMERCE_RECEIPT_TEST_URL=postgresql://feifei@127.0.0.1:55439/postgres \
PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest \
  backend/tests/test_buyer_review_scope_pg.py -o addopts='' -q
```

## 备份与回滚

服务器 `/opt/map/backups/20260908-commerce/` 保存 Catalog/Order/ERP/Support custom-format dumps，ERP 排除 `erp_agent_*`，未备份或恢复 Agent 控制库。备份 SHA 清单：

| 备份 | SHA-256 |
|---|---|
| catalog.dump | `55f1209bfe5a4af775d5478a95b23b7f203702981a97087dbf1de18694c1d22d` |
| order.dump | `6a871a701ebd721f7996a6a11e77ce4de087f0f3af8ebec320a535c840024303` |
| erp.dump | `3035ff923daa3a841418971f5d4755e7967d74498673c5f926ea7f1827c26b28` |
| support.dump | `dddb538a65e31c3bae56767da6e844131bf5b40a1d93e4a45c2899d4e14fb01f` |
| encrypted bundle | `7648d8571e6d9eecad889154002c32d266ee00c22424d6af4bb1366dfcb4b6be` |

异机加密副本及私有恢复密钥保存在本机 `/Users/feifei/MAP/.release-backups/20260908-commerce/`，目录 0700、文件 0600，Git 忽略且不能提交；本机已解密验哈希，临时明文已删除。Order dump 在独立临时库恢复成功并核对 10 笔订单/10 条 webhook；演练库 `shop_order_restore_test_20260908` 已删除，无生产恢复操作。

服务回滚清单 `/opt/map/releases/compose.rollback-commerce-20260908.yml` 已验证，保留升级前四个镜像 ID。回滚命令（未执行）：

```bash
docker compose -f docker-compose.yml -f releases/compose.rollback-commerce-20260908.yml \
  up -d --no-deps --no-build api shop-catalog shop-order shop-erp
```

回滚后需同步默认 override；DDL 为新增兼容结构，不自动 downgrade，不覆盖业务库。不建议为页面问题回退 Order 退款修复；可只回滚受影响服务，保留已验收的资金安全处理器。

## 当前边界

服务已运行在生产域名；Stripe 密钥仍为 test，云途仍为 sandbox。正式收款和发货需要相应正式账户凭据及真实经营配置，本次没有擅自替换。沙盒证据证明集成合约和幂等/退款链路，不证明真实结算、税务批准、正式渠道额度或承运商揽收 SLA。


## 最终接口复核

最终镜像的美国目的地商品详情返回 200、价格 4620 cents；准确规格
`MAP-HOME-KITCHEN-STD` 库存 36。带目的国的列表返回 200、16 件商品；准确 SKU 的
运费试算返回 200、1931 cents。四个服务均 healthy，最终 Order 重新采集的真实交易
文件 `/opt/map/releases/commerce-e2e-final-20260908.json` 与上述证据 SHA 一致。


## 浏览器最终验收

使用本机独立无头 Chrome 临时会话访问真实生产域名，没有读取个人浏览器存储。

- 首页分类导航、商品货架与图片正常；选择美国后进入商品详情，真实 SKU 及运费加载成功。
- 加入购物车后抽屉按“平台自营 · USD”分组；购物车显示精确 SKU，并完成服务器当前价格/库存核验。
- 进入该组结账，商品 USD 46.20、运费 USD 19.31、合计 USD 65.51；支付方式展示 Credit or debit card。没有再次填写地址、提交订单或付款。
- 本次浏览器监听未观察到页面脚本异常或本站 5xx；手机视口 390px 的 document scrollWidth 也为 390px。
- 截图：[首页](20260908-marketplace-desktop.png)、[商品详情](20260908-marketplace-product.png)、[结账](20260908-marketplace-checkout.png)、[手机首页](20260908-marketplace-mobile.png)。
- 隔离浏览器已关闭，购物车仅在该临时会话；专用本地 PostgreSQL 已停止。原个人浏览器锁屏不再阻碍本次验收。
