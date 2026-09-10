# 平台日志可视化验收 · 2026-09-09

## 已实现

- 首屏显示匹配日志、错误/严重、警告和来源数量；三组图表分别呈现时间分布、级别占比和来源前五名。
- 时间范围支持近 15 分钟、近一小时及全部已读取样本；关键词、级别和来源组合过滤。图表、数字、列表和导出使用同一筛选结果。
- 点击来源或级别图直接筛选；时间图附可展开数量表与柱形提示。
- 每页 50 条，按新到旧排序；长消息详情保留换行，支持键盘滚动、Escape 关闭、焦点约束及返回触发按钮。
- 打开详情或翻页暂停定时刷新；用户可恢复五秒刷新。JSONL 下载包含全部匹配样本。
- 空缓冲、无匹配和请求失败分别显示。刷新失败保留最后快照，指标显示“—”并提示过期数据。

## 数据边界

仍使用现有 `/v1/platform/logs?limit=1000`；只读取当前 Platform API 进程的最多 1,000 条内存日志，进程重启清空，不是持久日志库，不含其他服务完整日志。统计只基于这些样本，不意味着所选时间段的日志完整，也不据此判定服务健康。未写入业务数据，未改接口或扩大权限。DEBUG 是否被采集由后端日志配置决定。

## 验收结果

构建和类型检查通过；`logs.contract.mjs` 覆盖时间边界、组合过滤、错误计数、来源排序、时间桶总量守恒、空/无效时间。

隔离 Chrome 使用 86 条明确标注的合成日志，验证 50/36 分页、详情键盘及焦点返回、关键词+级别+来源组合过滤、JSONL 导出内容、503 旧快照/未知指标、空状态和 1280 桌面无文档横向溢出；无浏览器 JS 异常。截图均已检查，所有数字只是测试数据，不是生产运行状况。

- [看板](evidence/01-overview.png)
- [长日志详情](evidence/02-detail.png)
- [请求失败](evidence/03-error.png)
- [空缓冲](evidence/04-empty.png)
- [1280 桌面](evidence/05-desktop-1280.png)
- [交互结果](evidence/browser-verification.json)

```sh
npm --prefix webfront run build --workspace @map/console
node webfront/apps/console/src/lib/logs.contract.mjs
# 本机 console preview 在 4186；PLAYWRIGHT_MODULE 指向已安装的 Playwright
node webfront/scripts/verify-admin-logs.cjs
```

## 发布

用户在发布任务直接确认“上线”后，已发布 `admin-logs-20260909`，目录 `/opt/map/releases/admin-logs-20260909`。线上主入口 `index-CpDw3Cr0.js`、样式 `index-BvR0fj5c.css`。联合发布任务已确认公网资源、日志深链接、健康及匿名日志接口鉴权通过；ERP/Shop 挂载版本保持不变。此前的审批拒绝已由用户直接授权解除。浏览器截图仍为本机隔离数据验收，不声称已登录生产浏览器测试。
