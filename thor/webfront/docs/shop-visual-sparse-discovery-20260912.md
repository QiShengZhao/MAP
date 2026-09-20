# Shopfront 低密度视觉收口（2026-09-12）

## 范围

只处理 Shopfront 首页货架、搜索结果与相关推荐在真实 API 返回 1-2 条商品时的低密度呈现。没有修改 checkout、cart、consent、PDP、后端或真实商品/商家数据。

## 实现约束

- 1440px 使用有意的窄栅格，保留真实卡片数量，不复制卡片填充空白。
- 首页货架和搜索结果分别显示真实结果范围、继续浏览商品目录和探索商家的入口。
- 相关推荐仍与搜索结果独立，单独标识结束状态，不计入主结果数量。
- 390px 保持双列快速扫描，压缩重复辅助说明并保留可触控入口。
- 搜索命中依据改为买家可理解的名称、介绍、标签或实时目录说明。
- 无数据继续使用诚实空态，不把空态改成推荐商品。

## 验收证据

- 契约测试：`src/components/sparse-discovery.behavior.test.mjs`。
- 真实动态端口 Chrome Playwright：搜索 `42/42`，证据与 1440/390 截图在 `/tmp/map-t03-sparse-discovery-final-20260912/search-final/`；首页纵切 `74/74`，证据与 1440/390 截图在 `/tmp/map-t03-sparse-discovery-final-20260912/home-final/`。
- 本轮不使用 mock 或 `route.fulfill`，不部署、不支付、不执行 Git。

契约测试 `1/1` 通过，Shopfront typecheck 通过；上述真实验收均使用真实隔离 API 和 Chrome，runtime/console 错误为 0。原始首轮 sandbox loopback 失败保留在 `/tmp/map-t03-sparse-discovery-final-20260912/search/`，不计入通过数；未完成的生产部署、真实支付和真实商家数据验证仍不作为完成结论。

## 统一前端门禁关联

`sparse-discovery.behavior.test.mjs` 已按 runner 的 Node 22 `--test` 直执行方式接入 `MAPstore/webfront/scripts/verify-shop-development.mjs`。接入后的 v5 `scope all` 为 `61/61`（`57 unit + 2 typecheck + 2 build`），`not_run=[]`；报告为 `/tmp/map-shop-luna-full-release-final-20260912-v5.json`，完整 log 为 `/tmp/map-shop-luna-full-release-final-20260912-v5.log`。v4 `60/60` 报告与 log 保留，不被覆盖；v5 log 中 `24678`、`WebSocket server error`、`dependency re-optimization` 均为零命中。
