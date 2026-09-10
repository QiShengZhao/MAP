# Phase 4 · Batch 4B — 商城发现纵切

日期：2026-09-02 · 状态：**PARTIAL：真实目录降级已实现；预测/语义 API 与完整本地化未完成**

## 审计结论

| 能力 | 当前真实契约 | 4B 处理 |
|---|---|---|
| 传统关键词搜索 | `GET /v1/shop/products?q=...`，前端 `useProducts` 调用，支持 `category`、`sort`、`tag`、`collection`、`on_sale` 等参数 | 保留为默认、始终可用的路径；搜索页增加可键盘操作的查询框 |
| 零结果恢复 | 商品 API 返回 `fallback`、`suggestions`、`facets`、`did_you_mean` | 优先展示后端真实 `suggestions`；没有 suggestions 时再请求真实评分排序目录作为人工恢复入口 |
| 自然语言意图 | 未发现可供买家前台调用的预测搜索、意图解析或推荐解释 API | 只做确定性前端结构化读取（预算、场景、对象）并以可撤销条件展示；实际请求仍发送原始 `q`，不伪装成 AI 结果 |
| 推荐解释 | 未发现前台推荐解释字段或端点 | 结果证据仅引用返回的 `name`、`description`、`tags`；`created_at` 只有真实响应携带时才显示，缺失不补造 |
| 埋点 | `POST /v1/shop/track`，已有 `search` / `search_click` | 搜索完成后继续上报真实 `results_count`，补充解析出的条件和后端 `fallback` 标志；点击沿用现有事件 |
| i18n / RTL | 22 语言字典，未知键回退英文；Provider 设置 `document.dir` | 新增文案在英文权威字典注册，依赖现有 22 语言安全回退；条件按钮有显式 aria-label、焦点样式，RTL 由现有 Provider 接管 |

## 本轮已交付

- `src/lib/discovery.ts`：纯函数、确定性的意图条件模型和移除/恢复操作。
- `src/pages/shop.tsx`：搜索页查询框、结构化条件 chips、撤销、真实零结果 suggestions、人工目录恢复、字段证据说明与错误重试。
- `src/components/home.tsx` / `src/styles/marketplace.css`：收口首屏发现入口、实搜索 CTA、能力边界提示与键盘焦点可见样式。
- `src/api/client.ts` / `src/api/types.ts`：保留目录接口的 `fallback/suggestions/facets/did_you_mean` 元数据，不丢失真实契约。
- `src/i18n/en.ts`：新增发现体验文案 key；其他 21 个语种沿用现有英文回退机制。

## 明确未完成 / 未宣称

- 未实现预测搜索、语义召回、个性化推荐、推荐理由模型或价格/库存/类别的自然语言服务端过滤；这些需要后端 authority 与正式 API。
- 预算、场景和对象条件目前是可编辑的用户意图草稿，不代表后端已应用这些约束。移除条件后会重新调用真实关键词搜索，用户始终可以退回普通目录。
- 商品列表契约目前没有 `created_at`；因此生产结果不会显示“上架时间”。仅开发 mock 或未来真实响应提供合法时间戳时才显示。

## 验收门禁

1. TypeScript typecheck 通过。
2. Vite production build 通过。
3. 轻量契约验证覆盖：意图解析不改原始 catalog query；条件移除/恢复；API 列表 metadata 形状；22 语种新增 key 能通过现有英文 fallback。
4. 人工验收：普通关键词命中、后端 zero-result suggestions、无 suggestions 的热门目录恢复、API 错误重试、键盘提交/移除/撤销、`dir=rtl` 基础布局。

门禁结论：在后端没有预测搜索或解释 API 的前提下，4B 可以按“真实目录搜索 + 透明降级 + 可编辑意图草稿”验收；不得以 AI 推荐或语义过滤上线为名扩大能力边界。

本轮验证记录（2026-09-02）：`node --experimental-strip-types src/lib/discovery.contract.mjs` 通过（含错误态静态回归检查）；`npm run typecheck` 通过；`npm run build` 通过。此前共享包 JSX 解析阻塞已在并行工作区更新后消失，本轮不宣称修改了共享包。

4B 仍为 PARTIAL：本轮新增发现文案登记在英文权威字典，其他 21 个语种依赖既有英文回退机制；没有宣称已完成 22 语种逐语翻译。完整本地化仍归 4G 未完成项，并需继续跑 key 完整性门禁。
