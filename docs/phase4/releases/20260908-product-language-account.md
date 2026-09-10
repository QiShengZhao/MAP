# 商品语言与账户入口修复（2026-09-08）

## 范围

- 当前平台店铺 16 件商品的名称/说明补齐商城 22 个语种。保留 MAP Essentials 品牌、原文、商品 ID、SKU、价格、库存。
- Catalog 按请求语言搜索 names/descriptions，继续遵守店铺状态、币种、库存、评分等硬筛选。
- 购物车按语言重新读取商品显示文字；请求按商家和商品去重、最多 6 个并发，失败保留原文字。显示更新不修改数量、价格或结账分组。
- 已知 Edition/Standard 规格展示本地化，原规格标识保留。
- 账户页重构为品牌说明和登录/注册表单；支持显示密码、注册密码要求、验证码倒计时、错误反馈、账户快捷入口、游客入口，适配手机与 RTL。

## 数据维护

受控清单：`MAPstore/ops/catalog-translations-20260908.json`。译文基于当前英文原文；这不是商品真实性、库存真实性或服务时效的商务审核，也不是未来商品自动翻译系统。

在 Catalog 容器内执行：

```sh
PYTHONPATH=/srv/backend:/srv python MAPstore/scripts/apply_catalog_translations.py --manifest MAPstore/ops/catalog-translations-20260908.json
PYTHONPATH=/srv/backend:/srv python MAPstore/scripts/apply_catalog_translations.py --manifest MAPstore/ops/catalog-translations-20260908.json --apply --backup /tmp/catalog-translations-before.json
```

默认仅预检。写入必须先生成不可覆盖的 0600 备份，逐行锁定并验证 tenant、ID、slug、原文 SHA-256 与完整语种覆盖；保留已有非空译文。任一行不符合条件，整个事务不写入。新商品或原文变更应先更新并审核清单再执行；禁止重跑商品种子来补译文。

回滚：把原备份作为 `--manifest`，添加 `--restore --apply --backup <新的备份路径>`。只有当前译文与备份记录的写入结果完全一致才允许恢复，避免覆盖后续运营修改。

## 验证与发布

已部署至 https://shop.metaflowing.com/store/ ，仅替换 Catalog，API/Order/ERP 镜像保持原版本。Stripe/云途仍使用此前的 test/sandbox 配置。

- 运行镜像：`map-shop-catalog:account-language-06345b7b`
- 镜像 ID：`sha256:0f3034e568fe3978da5876084bd52eae3526900633e9080d2ed57329a502ed49`
- 源文件清单 SHA-256：`06345b7b1e410bf11b1f190913f6aaf323fbbd77619f7d8c4b04433350f1b00f`
- 上传压缩包 SHA-256：`67fdd14cd132cccaa71c8936087d3c402fb0b4b20590baba641bceb70ffb6086`
- VPS 发布目录：`/opt/map/releases/account-language-8de7d600/`（初始目录名保留，最终镜像/清单以上述 06345b7b 为准）。
- Compose：`/opt/map/releases/compose.account-language-8de7d600.yml`，同步默认 `docker-compose.override.yml`，`config --quiet` 通过；Catalog 为 healthy。
- 译文备份：`/opt/map/backups/20260908-account-language/catalog-translations-before.json`，0600，119312 字节。
- 预检发现首次镜像使用了错误 `/app` 路径，未切换生产；按实际 `/srv/backend` 修正后，dry-run 16 行通过，再执行 apply 16 行。新镜像通过 Catalog PostgreSQL 读回：16 商品 × 22 语种，中文键盘命中 1 行。

本地命令与结果：

```sh
PYTHONPATH=backend:. /private/tmp/map-marketplace-venv/bin/python -m pytest backend/tests/test_catalog_translations.py backend/tests/test_shop_marketplace.py backend/tests/test_shop_i18n.py backend/tests/test_shop_catalog.py -o addopts='' -q
# 115 passed；之后追加账户/规格全语种断言，单独重跑 test_shop_i18n.py：73 passed（与前项重叠，不相加）。
npm --prefix MAPstore/webfront/apps/shopfront run typecheck
npm --prefix MAPstore/webfront/apps/shopfront run verify:registration
npm --prefix MAPstore/webfront/apps/shopfront run verify:cart-groups
npm --prefix MAPstore/webfront/apps/shopfront run verify:cart-review
npm --prefix MAPstore/webfront/apps/shopfront run verify:purchase-path-ui
node --experimental-strip-types MAPstore/webfront/apps/shopfront/src/lib/cart-labels.contract.mjs
npm --prefix MAPstore/webfront/apps/shopfront run build
npm --prefix MAPstore/webfront/apps/shopfront run verify:production-assets
```

生产部署命令：

```sh
docker compose -f docker-compose.yml -f releases/compose.account-language-8de7d600.yml config --quiet
docker compose -f docker-compose.yml -f releases/compose.account-language-8de7d600.yml up -d --no-deps --no-build shop-catalog
```

公网隔离浏览器验收：22 种语言逐一核对 16 商品的名称、说明，价格/库存/币种/商品 slug/全部 SKU 字段与变更前快照相同；中文“键盘”精确命中目标商品。账户页在 1440px/390px 显示正常，密码显示切换、注册验证码字段通过；本地预览另验证阿拉伯语 RTL 无横向溢出。购物车实际加购后依次切换中文→英文→日文，名称更新，localStorage 中价格和数量等原始购物行完全不变；商品列表日文→中文更新正常，页面异常 0。全程未提交注册/登录、未发送验证码、未创建订单或付款。

[公网验收结果](evidence/20260908-language-account/public-checks.log)、[账户桌面截图](evidence/20260908-language-account/account-desktop.png)、[账户手机截图](evidence/20260908-language-account/account-mobile.png)、[日文购物车截图](evidence/20260908-language-account/cart-japanese.png)。商品卡片图像按视口懒加载，整页截图的未滚动区域可能仍显示占位。

代码回滚仅恢复 Catalog：使用之前的 `releases/compose.marketplace-20260908.yml` 执行同样的 `up -d --no-deps --no-build shop-catalog`，并同步默认 override。旧 Catalog 镜像 `map-shop-catalog:marketplace-eb5e0046` 已保留。需要撤销数据时，按上节的带当前值校验的 restore 流程执行；译文字段与应用镜像可分别回滚。
