# 多品类上货、交易与交付验收

2026-09-08，`product-types-b475af37` 已部署生产商城与 ERP；Stripe 与物流仍为沙盒模式。范围为 Catalog、Order、ERP、Gateway，未变更或部署 Agent/worker/scheduler。此记录确认工程链路，不把生成示意货品、测试证明或沙盒运单认定为商业备货或实际揽收。

## 交付范围

| 类型 | 商家入口、购买和履约 |
| --- | --- |
| 普通实物 | 沿用已验证 SKU、图册、实际库存、支付、订单和物流链路；所有 SKU 停用后不可购买 |
| 食品/美妆/保健品/医疗器械 | 销售策略、允许目的国、私有证明及哈希/有效期、平台审核队列；创建/修改/导入/上架和结账统一检查；变更审核内容或重新分类不能绕过审核 |
| 批次效期 | 实际仓库、SKU、批号、收货量和效期；过期或不满足剩余保质期的批次不能分配；预留/释放/出库可重试，分配保留订单追溯 |
| 带电/液体 | 渠道接受属性与目的地；结账和发货两次检查；云途仅使用已配置的批准申报码，未配置时阻止 |
| 数字交付 | 私有文件，订单绑定不可变交付版本；支付成功且所有权匹配才能下载；不收实物运费，不创建包裹；退款撤权 |
| 订阅 | Stripe Billing Checkout、订阅/发票持久台账、续费失败/恢复、到期停订、换卡/账单门户、退款停续订与撤权 |
| 定制 | 必填文本/选项与交期；相同 SKU 的不同定制内容在购物车分行，订单、合单和 ERP 保留生产要求快照 |
| 预售 | 销售起止、承诺交付日期、独立额度；并发锁定额度，实际入库与订单释放分开，避免虚增库存 |

ERP 已接入商品销售配置、证明上传/审核、批次入库、渠道配置和订单交付信息。指定交付/证明上传路径允许 10 MiB 文件，公开 DTO 不返回私有文件定位信息；平台证明读取限定审核权限与目标租户。商城新增类型提示覆盖 22 种语言。商品名、说明及真实 SKU 资料仍需商家提供并审核。

## 验证证据与边界

- 主服务回归 61 项通过；之后类型/渠道针对性 15 项、类型/SKU 最终 14 项通过，包含重叠，不相加。覆盖真实服务数据库和进程内 HTTP 服务互调；支付/物流状态在该层使用显式测试替身。
- 真实 PostgreSQL：三个归属库的增量迁移、重复应用、权限/RLS、平台连接拒绝共 4 项通过；实际并发库存/预售 1 项通过，20 个买家争抢 3 个预售额度只成功 3 个。测试隔离 schema，清理完成。
- Shop/ERP 类型检查、生产构建通过；浏览器验证必填定制拦截、不同定制内容分行、订阅提示、ERP 策略保存与批次表单。390px 买家页面无横向溢出，无页面 JS 异常。截图位于 `evidence/20260908-product-types/`。
- 生产真实 MinIO：写入私有交付文件、按已付订单下载并逐字节比对，完成后删除。
- 公网商城、ERP、目录均 200，商品策略公开字段存在，未登录平台审核接口 401；运行容器健康并核对最终文件 SHA-256 清单（Catalog 64、Order 15、ERP 23、API 33 个文件）。

### Stripe 真实沙盒

受控测试订单 `SHOP-TYPE-1788857187` 是 Order 域私有验收夹具，没有发布 Catalog 假商品或更改真实库存。商家上货到生成订单的路径由上述服务互调验证；本探针独立验证实际 Stripe、验签回调、持久化和公网下载链路。

| 检查 | 实际结果 |
| --- | --- |
| 官方测试卡，USD 1/月 Checkout | Stripe paid，真实签名回调后订单 paid、订阅 active、首期发票 paid |
| 下载权限 | 未付款 403；付款后 200 且内容一致；错误所有者凭证 404 |
| 账单门户 | 200，返回 Stripe Billing 门户 |
| 到期停订 | `cancel_at_period_end=true`，当期下载仍 200 |
| 周期调整 | 无比例计算重置没有生成第二笔账单；`always_invoice` 产生 USD 0 的 `subscription_update` 已付账单，商城记录两张发票 |
| 全额退款 | 原 USD 1 退款 succeeded，订单 refunded，下载 403、权限 hold |
| 清理 | 订阅 canceled，私有对象删除，保留测试订单/发票/退款审计记录 |

**没有将 USD 0 周期调整认定为付费续费成功。** 未等待自然到期、未在实际供应商执行拒付续费；付费续费、失败后恢复和延迟事件不能覆盖新状态的行为由服务集成测试验证。真实沙盒结果见 [结构化证据](evidence/20260908-product-types/stripe-sandbox-acceptance.json)。周期测试参考 [Stripe 官方计费周期说明](https://docs.stripe.com/billing/subscriptions/billing-cycle)，以实际供应商返回为验收依据。

## 发布与迁移

最终 Compose：[compose.product-types-b475af37.yml](compose.product-types-b475af37.yml)，已同步 VPS `/opt/map/docker-compose.override.yml`。

- API：`map-api:product-types-b475af37-api2`，实际加载 `/srv/MAPstore`；修正共享上传中间件目录后健康。
- Catalog：`map-catalog:product-types-b475af37-catalog2`，追加停用 SKU/预售窗口可售状态修复。
- Order：`map-order:product-types-b475af37`。
- ERP：`map-erp:product-types-b475af37`，继承既有私有 S3 配置。
- 镜像 ID、备份字节数与 schema 门禁：[生产记录](evidence/20260908-product-types/production-deployment.json)。运行文件清单：[最终清单](evidence/20260908-product-types/final-runtime-manifest.json)。

三个电商数据库在迁移前分别 `pg_dump -Fc`，备份位于 VPS `/opt/map/backups/20260908-product-types/`，目录 0700、文件 0600，`pg_restore -l` 均可读取；保留部署前 Compose。迁移只增加销售策略/交付快照、批次仓库字段和订阅、发票、批次分配台账，拒绝平台/Agent/共享连接，验证三库角色、表归属、RLS、唯一约束及 DML 权限。

生产执行入口（从 `/opt/map`，私有连接不写入文档或日志）：

```sh
docker run --rm --network map_default --env-file /opt/map/releases/product-types-b475af37/schema-admin.env --entrypoint python map-erp:product-types-b475af37 /srv/backend/scripts/product_types_schema_release.py apply-and-verify
docker compose config --quiet
docker compose up -d --no-deps api shop-catalog shop-order shop-erp
docker run --rm --network map_default --env-file /opt/map/releases/product-types-b475af37/schema-admin.env --entrypoint python map-erp:product-types-b475af37 /srv/backend/scripts/product_types_schema_release.py verify
docker ps --format '{{.Names}} {{.Status}}'
```

测试重现入口（项目根目录；PostgreSQL URL 指向隔离本地测试库）：

```sh
PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest backend/tests/test_product_type_commerce.py backend/tests/test_sku_commerce_flow.py backend/tests/test_order_operations.py backend/tests/test_inventory_integrity.py backend/tests/test_sandbox_fulfillment.py backend/tests/test_stripe_webhook_receipts.py backend/tests/test_payment_provider.py backend/tests/test_trade_fact_persistence.py -o addopts='' -q --disable-warnings
PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest backend/tests/test_product_type_commerce.py backend/tests/test_carrier_routing.py -o addopts='' -q --disable-warnings
COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://feifei@127.0.0.1:55439/postgres PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest backend/tests/test_product_types_schema_release.py backend/tests/test_sku_stock_pg.py -o addopts='' -q --disable-warnings
```

回滚须先关闭新类型销售并处理开放订单/订阅，再使用固定旧镜像；保留增量 schema 和交易台账，不通过删除表回滚。不应在存在新交易时直接恢复旧备份；灾难恢复须停写并对账。

## 正式营业条件

工程入口已接通，但现有 16 个货品仍有生成示意图片和未核验规格。真实上货必须用供应商/自有真实资料、准确 SKU 图片、实际库存与有效证明。目的国销售资格、批次资料及云途特殊货物渠道需要实际业务配置。正式收款前完成同模式密钥/门户/回调、税务注册与税额设置，并开通真实物流账号后复核。不支持无条件销售所有商品、所有国家，也未声称实现冷链、预约服务、数字版权保护或各司法辖区自动合规判定。
