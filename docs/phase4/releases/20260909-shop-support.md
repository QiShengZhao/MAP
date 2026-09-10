# Shop 买家客服会话 · 2026-09-09

## 交付范围

Shop 全局右下角平台客服入口；商品与订单页“联系商家”；个人中心消息记录与联系我们页聊天入口。再次咨询同一平台、商品或订单时恢复最近会话，不直接重复创建工单。商品/订单页打开窗口保留当前页面和查询条件，关闭后可继续购物。

桌面对话窗口、手机全屏，原生 dialog 约束焦点与 Escape 关闭、关闭后恢复焦点。移动端跟随 visualViewport 与安全区，输入时可用高度变化后保持会话底部；阅读历史时不被新消息强制滚动。桌面 Enter 发送/Shift+Enter 换行，输入法组词不触发发送；触屏保留换行并通过按钮发送。未登录保留咨询对象，登录后返回聊天。访客订单继续保留原订单查询与联系表单；本轮聊天要求登录。

草稿按买家/租户/目标会话隔离，sessionStorage 24 小时有效；发送失败保留正文与请求 ID，可重试；重开窗口和同浏览器会话刷新恢复草稿。自发消息回执不推进未看到的客服回复阅读游标。消息每 5 秒轮询、关闭窗口时未读队列每 20 秒更新，不声称 WebSocket、客服在线或买家已读。客服文字中文/英文，其他语种使用英文；不更改商城其余翻译。

## API 与数据

`/v1/support/buyer/tickets`（本人会话列表/创建）、`/destination`（恢复相同咨询目标）、`/tickets/{id}`、messages 历史与增量分页、read 游标。即使账号拥有平台管理员权限，买家 API 仍只能查看本人数据；内部备注/操作记录永不返回。商品卖家来自 Catalog 商品 DTO，订单卖家来自 Order 验证本人订单 RPC；店铺名称来自 Platform。新字段 `support_tickets.buyer_context` 保存验证后的咨询对象快照与服务端请求摘要，摘要不返回买家。迁移 `0191` 仅增量添加，不清理历史数据。

PostgreSQL 买家事务锁使并发建会话/配额判断串行，确定性会话 ID 与消息唯一索引防止请求重试重复；消息发送使用会话行锁。买家继续发送会重新开启已关闭会话。单条最多 10000 字，活跃会话数量保留原上限 20。

## 验证记录

- 本轮合计 44 个 HTTP/业务回归场景通过（原有 38 个 Support/desk/SLA/guest/跨域场景 + 新增 6 个买家场景），包括真实 Order→Support→商家队列链路。
- 临时 PostgreSQL 3 项通过：旧字段集增量迁移重放、买家/卖家 RLS、客服及买家并发发送去重、买家并发创建去重。
- `JSDOM_MODULE=/tmp/map-support-dom/node_modules/jsdom node MAPstore/webfront/scripts/verify-buyer-support.cjs`：实际 React DOM 恢复已有会话、列表返回、草稿关闭/刷新/账号隔离、失败重试复用请求键、避免误确认未读等通过。
- `npm --prefix MAPstore/webfront/apps/shopfront run typecheck` 与 `npm --prefix MAPstore/webfront run build:shopfront` 通过。
- 真实浏览器通过 CUA 检查未登录入口/关闭焦点、桌面 1280×860 与手机 390×844/390×420 布局；本地隔离 fetch fixture 检查失败保留和重试后的消息气泡与输入区域。测试覆盖使用真实组件；fixture 仅在 localhost，验收后移除，未写生产业务数据。

复现后端：

```sh
PYTHONPATH=backend:backend/tests:. .venv-test/bin/python -m pytest backend/tests/test_support.py backend/tests/test_support_sla.py backend/tests/test_support_guest.py backend/tests/test_support_desk.py backend/tests/test_platform_order_support_rpc.py backend/tests/test_support_buyer.py -q -o addopts=''
SUPPORT_DESK_TEST_URL=postgresql+asyncpg://feifei@127.0.0.1:55441/postgres PYTHONPATH=backend:. .venv-test/bin/python -m pytest backend/tests/test_support_desk_pg.py -q -o addopts=''
```

## 发布

已发布至 `/opt/map/releases/shop-support-20260909`。入口：[平台客服](https://shop.metaflowing.com/store/?support=platform)、[消息中心](https://shop.metaflowing.com/store/messages?support=history)。Support 镜像 `map-support:shop-buyer-20260909`；Catalog/API 保持原镜像，仅更新 Shop 静态挂载。生产 Support 增加 `CATALOG_SERVICE_URL=http://shop-catalog:8000`。只有 Support/Catalog/API 容器重建，其他容器 ID 未变化；ERP/Admin 静态挂载保留。

专属 Support 数据库已 pg_dump 并在独立临时库完成恢复演练，迁移 apply-and-verify 通过且无未路由订单工单。公网 53 文件（52 非 HTML 文件 SHA-256 + 静态 HTML）、5 页面入口、2 健康入口、4 买家接口匿名拒绝检查通过。另执行生产 Support readiness 200、Support→Catalog 内部鉴权只读 DTO 调用，未创建生产业务数据。

首页 `/store/` 的 HTML 来自已核实的 `_inject_home` 服务端函数，验收生成并保存该函数的准确预期，再与公网逐字比较；其他页面与原始构建一致。仅剔除已确认的 Cloudflare analytics 注入，不忽略任意 HTML 或资源差异。该既有 SEO 注入仍含旧品牌标题及 localhost 结构化链接，已记录，本轮未修改 SEO 后端；浏览器运行后的标题由新版前端覆盖。

`compose-before.yml`、旧静态文件及数据库备份保留在 VPS 发布目录。恢复 override 后执行 `docker compose up -d --no-deps --no-build shop-support shop-catalog api` 回滚应用；增量字段保留，避免丢失会话信息。验收脚本与结果见 [evidence/20260909-shop-support](evidence/20260909-shop-support/)。

本轮真实浏览器交互验证在本地隔离会话完成；生产浏览器工具超时，未完成生产账号登录后的买家/客服双端聊天验收。该项不以匿名接口或 fixture 测试代替。
