# 客服会话工作台生产发布 · 2026-09-08

发布目录：`/opt/map/releases/support-desk-20260908`。真实入口：[ERP 客服接待](https://erp.metaflowing.com/erp/customers?tab=support)。本次 ERP 包含同期冻结的 11 主导航、工作区合并和桌面整理。

## 交付范围

三栏客服接待：会话队列、搜索/分页、历史与增量消息、客户/店铺/订单真实上下文；本店与平台范围隔离，认领冲突保护、优先级/状态、内部备注与操作记录、快捷话术。草稿按账号/工作空间/会话隔离，在当前浏览器会话保留最多 24 小时；发送失败保留正文与同一幂等键。服务端消息幂等唯一索引与工单行锁防止并发重复发送。备注与操作记录不会返回买家/访客接口，也不发客户邮件。

每 5 秒可见页面轮询；未读为当前客服的阅读游标，不代表买家在线或买家已读。右侧订单信息仅供上下文，不执行退款/物流操作。附件上传、WebSocket 推送、跨平台外部客服渠道及自动分配不属于本轮已交付能力。

## 发布与回滚

- Support 镜像 `map-support:support-desk-20260908`，以现有生产 Support 镜像为基础，仅替换本轮文件。
- Order 镜像 `map-order:support-desk-20260908`，仅新增订单 brief 的卖家、币种与总金额 DTO。
- API 保持原镜像，只更新 ERP 静态挂载。Admin 保留上一发布挂载。
- Support 专属库 pg_dump 备份，完整恢复至临时数据库并核对工单数后删除演练库；备份校验在 evidence 中，备份正文只在 VPS 私有发布目录。
- 专属迁移脚本 apply-and-verify 成功，RLS 与幂等索引验证通过，无未路由订单工单。未执行全仓迁移链。
- 只重建 API、Order、Support；其他容器 ID 均未变化。
- `compose-before.yml`、旧 ERP 文件及数据库备份保留在发布目录。恢复 override 后运行 `docker compose up -d --no-deps --no-build shop-order shop-support api` 回滚应用。数据库采用保留数据的增量迁移，应用回滚不删除新增字段或消息。

## 验证

```sh
PYTHONPATH=backend:. .venv-test/bin/python -m pytest backend/tests/test_support.py backend/tests/test_support_sla.py backend/tests/test_support_guest.py backend/tests/test_support_desk.py backend/tests/test_platform_order_support_rpc.py -q -o addopts='' --disable-warnings
# 38 passed
SUPPORT_DESK_TEST_URL=postgresql+asyncpg://feifei@127.0.0.1:55441/postgres PYTHONPATH=backend:. .venv-test/bin/python -m pytest backend/tests/test_support_desk_pg.py -q -o addopts=''
# 2 passed；仅限独立临时 PostgreSQL
JSDOM_MODULE=/tmp/map-support-dom/node_modules/jsdom node MAPstore/webfront/scripts/verify-support-desk.cjs
# PASS：实际 React DOM、空态/三栏会话、草稿恢复与账号隔离、失败重试幂等、备注、话术、搜索与店铺范围
npm --prefix MAPstore/webfront run build:erp
# TypeScript + production build passed
git diff --check
```

公网 25 个 ERP 文件校验通过（24 个非 HTML 文件 SHA-256、HTML 仅剔除已确认的 Cloudflare analytics 注入），7 深链接、4 健康入口、8 客服匿名拒绝检查通过。生产注册新客服路由，Support readiness 200。证据：[evidence/20260908-support-desk](evidence/20260908-support-desk/)。

客服本轮页面交互验证使用实际 React/jsdom 与隔离 API fixture，不等同真实浏览器截图或登录生产双端聊天。本次未获得生产登录会话，也未创建生产测试账号/伪造业务会话；不宣称已完成登录后的生产聊天验收。同期 ERP 导航浏览器验收见 [ERP 设计记录](../erp-design/README.md)。
