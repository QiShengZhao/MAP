# Luna 并行开发交接（2026-09-11）

用户明确要求改由 Luna 并行开发，主代理继续负责协调与验收。关闭已完成或额度耗尽的 Terra 代理释放并发名额，代码与验收证据保留。

| 工作线 | Luna | 独占范围 |
| --- | --- | --- |
| 1 | Hubble | 商城首页、专属组件与样式，保留已有视觉方向和真实数据边界 |
| 2 | Aristotle | 平台类目映射维护界面，复用已实现 Catalog API，不重建后端 |
| 3 | Kant | 现有订单详情退款摘要展示、退款类型及中英文文案，不替换交易路由 |
| 4 | Zeno | ERP 排期待办专属 harness/Playwright，从原任务交接服务后完成隔离与取消流程 |

写集限制：首页与类目运营界面不得改订单共享文件；退款线独占 api/types.ts 对应字段、i18n 对应文案及 shop.tsx 订单区域。主代理维护 README、全量回归入口与综合验收。ERP 仅桌面，Shopfront 保留桌面和手机。未授权提交、推送、部署、真实支付或外发消息。

交接基线：前端26组回归、商城24项真实旅程、类目PG/API4项、退款API3项、退款安全与履约32项已有各自范围证据。退款前端尚未接完，ERP整轮尚未通过；不能把这些局部结果视为整个计划完成。旧ERP代理已停止新编辑并关闭；接手者先核对实际进程，不按历史PID盲目终止，不重复启动活跃测试，不清公共数据库。

## Luna阶段真实发现

类目编辑回填与typecheck通过，组件fixture缺I18nProvider未通过。首页真实Playwright发现form action根路径使/store部署搜索404；查询参数虽保留，结果页面未通过。截图已生成不等于首页完成。新问题连同fetchPriority警告保留，待获准集中修复。

## 本轮续作结果：2026-09-11

- Hubble：首页 basename 搜索与首屏 React 属性警告修复，真实 Playwright 17/17；证据 `/tmp/map-homepage-real-playwright-20260911-fixed2/evidence.json`。继续新增真实 React 挂载的首页行为测试，原源码契约保留，不混称。
- Aristotle：映射组件测试使用真实 I18nProvider，组件及契约 3 项通过，Shopfront typecheck 通过。
- 主代理：统一回归 30/30，命令退出 0，报告 `/tmp/map-shop-luna-full-20260911.json`。该结果不代表外部支付提供商或生产部署验收。
- Zeno：继续负责平台类目映射真实服务 Playwright CRUD 与权限隔离验收，不改共享业务文件、README、统一 runner。
- Kant：退款实际买家页面仍阻塞于新验收脚本的默认中文/英文按钮定位不匹配，以及隔离 harness 缺少 storefront_internal_api._raw_get_db 绑定；仅诊断完成，尚未修复，未计作通过。
