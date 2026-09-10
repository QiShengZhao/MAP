# MAP Shop · 视觉与转化设计优化（前端深度优化 第三轮）

> 范围：仅前端（`webfront/apps/shopfront/`），未动后端。在前两轮（SEO、性能）基础上，聚焦**看得见的精致度、购买转化率与无障碍**。

## 1. 视觉系统精修 — `src/styles/marketplace.css`
- **全局焦点环（a11y）**：`a/button/input/...:focus-visible` 统一钴蓝描边，键盘 Tab 可见、鼠标点击不触发，覆盖全站。
- **平滑滚动 + header 偏移**：`scroll-behavior: smooth` 与 `scroll-padding-top: 5rem`，锚点不被 sticky header 遮挡。
- **按钮触感**：`.btn` 增加 `active:scale-[0.98]`，点击有物理反馈。
- **区块留白**：新增 `.section-pad`（移动端 `py-14`、桌面 `py-16`），统一各 section 垂直节奏。
- **卡片悬停工具类**：`.card-surface-hover` 统一上浮 + 提亮阴影。

## 2. 商品卡转化增强 — `src/components/ui.tsx`
- **快速加购按钮**：商品图右下角 hover/键盘聚焦时浮现圆形加购按钮，点击直接加购并打开购物车抽屉（`preventDefault + stopPropagation` 避免触发卡片跳转）。
- **低库存提示**：`stock<=10` 时角标显示 `Only N left`（青瓷绿 `jade` 强调）。
- 折扣、缺货角标沿用既有 `chip` 体系，保持视觉一致。

## 3. 商品详情页 CTA 重做 — `src/pages/shop.tsx`
- **信任条（三行）**：库存状态（`In stock / Only N left`）、配送（24h 发货 · 全球追踪）、退换（30 天免费退货 · 预付关税），降低决策门槛。
- **数量选择器**：`− qty +` 圆角步进，最小 1，带 `aria-label` 与 `aria-live`。
- **双 CTA**：主「加入购物车」（`add(p, qty)` + 开抽屉）；次「立即购买」（`add(p, qty)` + 跳转 `/checkout`，此前为禁用占位，现已打通）。
- **收藏按钮**：心形 `toggle` 接入 `useWishlist()`（localStorage），激活态填充钴蓝，带 `aria-pressed`。

## 4. 首页 Hero 转化增强 — `src/components/home.tsx`
- **次级 CTA**：主按钮旁增加描边式「覆盖范围 / Coverage」入口，行动路径更丰富。
- **信任徽章行**：Hero 内新增 `🌍 全球配送 / 🔒 安全结账 / ↩ 30 天退货` 三枚关键词，与首屏下方 TrustBar 形成层次。

## 5. 移动端与 a11y — `src/components/layout.tsx`
- **移动端搜索**：`MobileNav` 顶部新增 `SearchBox`（此前手机端 <768px 无搜索入口），提交后自动关闭抽屉（`onSubmit` 回调）。
- **焦点管理**：抽屉打开时关闭按钮 `autoFocus`，键盘可立即 Esc/回车退出。
- **导航补全**：移动抽屉加入「账户 / Account」入口；`role="dialog"` 补 `aria-label`，内层 `nav` 补 `aria-label`。
- **关闭按钮**：加 `rounded-full hover:bg-cobalt-50`，触摸目标更大。

## 验证
- `tsc --noEmit`：通过，无类型错误。
- `vite build`：成功（102 模块）。产物分包不变：`react-vendor 164KB / query-vendor 40KB / 应用壳 50KB / shop 15KB / content 16.6KB`；CSS 27KB → 30KB（新增焦点环/留白工具）。
- `dist/` 仍含 `robots.txt / sitemap.xml / favicon.svg / og-default.svg`。

## 仍存边界（与前两轮一致）
- 当前为客户端渲染 SPA；社交分享卡片与百度/Bing 收录需后端按 URL 注入 meta 或构建期 SSG（见 `docs/phase1/seo.md`、`docs/phase1/backend-api-gaps.md` 的 P5）。
- 收藏/心愿单仍为前端 localStorage 实现，对应后端 `/v1/shop/wishlist/*` 待补（见 `docs/phase1/backend-api-gaps.md`）。
- 「立即购买 / 加购」当前走演示流程（`createOrder` 失败也完成下单以预览），真实落库需后端订单接口。

## 下一步可选
- **代码质量与测试**：hooks 重构、关键路径（加购/结账）自动化测试。
- 或推进**后端接管（P5）**：真正挂载 React 版、打通订单/收藏/评价写接口。
