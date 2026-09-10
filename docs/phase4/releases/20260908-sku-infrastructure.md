# SKU 基础设施验收与测试商品清理

2026-09-08，用户明确授权现有商品均为测试数据，可以删除。此次交付为商品/SKU 基础设施，不补造“真实”货品、规格、图片或库存。

## 已实现

- ERP 结构化规格编辑：品类模板仅提供维度名称；填写真实选项，预览组合，删除不售卖组合，再原子提交。最多 5 维、单次 100 个新 SKU，可分批扩展；已有组合自动跳过。
- 独立 SKU 身份、价格、库存、重量、图片及新增条码字段。SKU 表展示对应图片和条码；库存修改继续通过库存流水，不能在普通编辑中覆盖。
- 原子调整规格结构：`POST /v1/erp/products/{id}/variant-schema` 转发 Catalog 归属接口。提交全部现存 SKU 的新映射及旧规格快照；拒绝漏映射、重复组合、跨租户、过期编辑、预留库存和未完成订单。保留 SKU ID、编码、库存、图片和价格，商品转草稿重新核验；历史订单快照不改写。单 SKU 身份/规格修改也经过订单保护，审核内容变化会使审核失效。
- 商城首维度展示 SKU 缩略图；缺货、不存在组合有视觉及无障碍提示，仍允许切换以走出稀疏组合。不存在的组合不能购买，不静默替换为其他 SKU。图片、价格与购物车始终使用准确 SKU。
- 旧 `seed_luna_catalog_products.py` 的写入路径已禁止，不能再次将生成商品、占位规格和虚拟库存发布到商城。

## 验证

- 最终服务回归 25 项通过：`test_sku_commerce_flow.py`、`test_shop_variants.py`，含真实服务路由与分域数据库；付款和对象存储在此层使用测试替身。覆盖图册上传、独立 SKU 图片、下单快照、准确扣减/取消回补、出库幂等、规格重建、条码保留、跨租户、冲突和有订单时拒绝重建。
- 真实 PostgreSQL 5 项通过：`test_product_types_schema_release.py`、`test_sku_stock_pg.py`。条码增量迁移、重放、RLS/权限及并发抢库存/预售额度均验证。
- ERP、商城生产构建与类型检查通过；ERP 矩阵解析/提交契约检查通过。
- ERP 浏览器：六组合预览、重复编码/负库存拦截、失败保留草稿、成功批量提交、搜索、深链/刷新/返回、390px 布局均通过。
- 商城浏览器：不存在组合阻止购买；有效 SKU 的图片/价格正确，购物车保存 `blue-m`、2700 分及对应图片；指定 SKU 深链恢复正确，390px 无横向溢出，无页面 JS 异常。浏览器商品资料仅在隔离会话中模拟，没有公开发布。
- **生产真实 ERP→Catalog RPC**：临时私有草稿创建 2 色×3 尺码共 6 SKU，重建为三维（增加包装维度），SKU ID/编码、价格、条码、库存保持一致，商品未发布。验证后草稿已删除。

复现入口（项目根）：

```sh
PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest backend/tests/test_sku_commerce_flow.py backend/tests/test_shop_variants.py -o addopts='' -q --disable-warnings
COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://feifei@127.0.0.1:55439/postgres PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest backend/tests/test_product_types_schema_release.py backend/tests/test_sku_stock_pg.py -o addopts='' -q --disable-warnings
npm --prefix MAPstore/webfront/apps/erp run verify:sku-matrix
npm --prefix MAPstore/webfront run build
```

## 清理与发布

清理前 Catalog/Order/ERP 分别 `pg_dump -Fc`，`pg_restore -l` 可读取。VPS `/opt/map/backups/20260908-sku-infrastructure/`：156656、189564、388410 字节，目录 0700、文件 0600。操作限定预先快照的 16 个商品 ID，使用原有 ERP→Catalog 删除链路及订单/预留保护。

已删除 16 商品、16 SKU，清理对应 2 条未锁定测试库存记录；历史订单、退款、库存流水保留。临时六 SKU 验收草稿也已删除。Catalog 最终 Product/Variant 均为 0，商城普通目录和跨店目录返回 200、商品列表为空。

- Catalog `map-catalog:sku-infrastructure-20260908`，镜像 ID `6ccf871363acdca5d6f4c2439a8c105d59dea0ba21bdde7a6b57bfbf521c1e55`。
- ERP `map-erp:sku-infrastructure-20260908`，镜像 ID `8a2c82e2ed57a37dffa9f0d85b2d1b9c5bcbc8dd64f0caaf7bc8ee96c90f88a3`。
- API 保留 `product-types-b475af37-api2` 镜像，重新挂载静态文件。ERP 在 `/srv/MAPstore/static/erp`，商城实际由 Catalog 的 `/srv/backend/MAPstore/static/store` 提供。首页存在 SEO 注入，必须核对模块引用和实际资源，不只比较首页 HTML 字节。
- 三库增量门禁 `product_types_schema_release.py apply-and-verify` 通过；此次仅新增 Catalog SKU 条码列，其余既有门禁重复验证。Catalog/ERP 运行中 6 个补丁文件逐一匹配 SHA-256，见 [清单](evidence/20260908-sku-infrastructure/runtime-manifest.json)。
- [最终 Compose](compose.sku-infrastructure-20260908.yml) 同步 VPS 默认 override。Order、Agent、worker、scheduler 未部署，收款和物流保持现有沙盒模式。

回滚：先停新写入，恢复 VPS `releases/sku-infrastructure-20260908/compose-before.yml` 并重建受影响服务；保留增量条码列与交易记录。不要为应用回滚恢复旧商品备份，否则会重新发布已明确删除的测试货品。恢复数据需单独判断并对账。

## 业务边界

没有真实商品资料时，目录保持为空。系统允许真实单规格商品，不要求凑多个 SKU；多规格商品由商家录入真实维度与对应资料。可选条码保存并不等于认证 GTIN。此次未宣称实现外部平台全量同步或覆盖竞品全部能力。
