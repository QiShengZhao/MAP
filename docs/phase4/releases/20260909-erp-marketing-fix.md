# ERP 营销白屏修复 · 2026-09-09

`/erp/marketing` 的总览接口返回数值 `campaigns`、`flows`、`segments`。前端通用解包方法把数值当成对应列表，隐藏的指标弹窗在组件渲染时执行 `campaigns.find(...)`，抛出 `TypeError: campaigns.find is not a function`。由于没有路由错误边界，React 卸载整棵页面树，连侧栏一起空白。

修复：只将实际数组解包为列表；总览统计仍读取原数值。路由页面新增错误边界，保留外层导航，提供重新加载与返回首页，切换路由重置错误状态。不改变营销 API、活动数据或投递行为。

使用实际 React 组件和后端总览响应字段形状，修改前复现准确异常，修改后以下命令通过：

```sh
JSDOM_MODULE=/tmp/map-support-dom/node_modules/jsdom node MAPstore/webfront/scripts/verify-marketing-render.cjs
npm --prefix MAPstore/webfront run build:erp
git diff --check
```

回归覆盖：非零总览计数、总览/人群/活动/流程/模板切换、接口失败仍展示错误提示，以及控制性页面异常时导航保留并能返回首页。

发布目录 `/opt/map/releases/erp-marketing-fix-20260909`，只更新 API 的 ERP 静态挂载并重建 API；其他服务容器 ID 未变。旧静态资源与 `compose-before.yml` 保留，可恢复 override 后只重建 API 回滚。证据见 [evidence/20260909-erp-marketing-fix](evidence/20260909-erp-marketing-fix/)。公网 25 个 ERP 文件（24 个非 HTML 资源 SHA-256 与 HTML 对照）、3 个营销深链接、2 个健康入口、2 个匿名权限拒绝检查通过。页面交互回归为本地真实 React DOM 测试，未宣称生产账号登录后的交互验收。
