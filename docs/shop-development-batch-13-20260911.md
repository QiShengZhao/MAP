# 第十三批：T06 买家商品路径完整真实纵切

日期：2026-09-11

在已有商品详情/Offer 基线之上，新增专属自包含 runner，启动真实 Platform gateway、Catalog、Order 和 Shopfront。两个隔离商家使用真实类目、长标题缺图商品、精确多 SKU、空类目与仅 US 配送区。

覆盖首页、搜索、类目到 PDP、规格选择、精确 SKU 加入真实购物车、长标题、缺图、空目录、失效 SKU、DE 报价失败、两个商家卖家上下文，以及 1440px/390px 无横向溢出。验收使用系统 Chrome Playwright，不使用 `route.fulfill`、业务 mock、扣款或部署；临时数据和服务由 runner 清理。

运行：

```bash
MAP_PYTHON=/tmp/map-shop-delivery-20260910-venv/bin/python \
T06_PLAYWRIGHT_RUNTIME=/absolute/path/to/playwright/index.mjs \
node MAPstore/webfront/apps/shopfront/acceptance/t06-complete-vertical.runner.mjs
```

证据写入 `/tmp/map-t06-complete-vertical-*/evidence.json`。既有 T06 商品详情/Offer 验收先行作为基线，本批只记录新增完整纵切，不代表生产部署。

## T06 真实验收落盘（2026-09-11）

最终专属验收通过，证据为 `/tmp/map-t06-complete-vertical-1789124537937/evidence.json`：1440px/390px 共 38 项断言全部通过。失败记录保留；仅修复了买家类目页错误调用单店 Catalog endpoint、验收脚本的真实 basename/主操作/购物车名称定位，以及预期报价 422 的证据分类。
