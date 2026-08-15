# Phase C Closeout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将二期批次 C 的 C3-C7 从服务层实现收口为可通过真实 API、事务、租户隔离和前端构建验证的交付状态。

**Architecture:** 复用现有订单、目录、outbox 和 storefront 服务边界。捆绑库存展开只增加订单现有原子扣减路径的输入，不新建跨库直查；storefront 页面由已有 `/pages/:handle` 路由消费模块 API；UGC 继续由 catalog 负责公开读和审核，订单状态机负责妥投邀请事件。

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy async, Alembic, pytest, React 18, React Query, TypeScript, Vite.

---

## 文件地图

- Modify: `services/shop_order/api.py` - 捆绑下单展开、子件库存扣减和订单库存同步。
- Modify: `backend/app/domain/models.py` - 订单行保存捆绑子件快照。
- Create: `backend/alembic/versions/20260815_0098_order_bundle_snapshot.py` - 为存量订单行增加可回补的组成快照列。
- Modify: `backend/app/infra/service_client.py` - catalog 捆绑定义内部客户端。
- Modify: `services/shop_catalog/internal_api.py` - catalog 捆绑定义和库存可用性内部端点。
- Modify: `services/shop_order/promo_engine.py` - 仅在测试暴露出缺口时修正 C3 规则语义。
- Modify: `services/shop_catalog/product_model.py` - 复用并收紧捆绑展开、关系和租户校验。
- Modify: `services/shop_catalog/product_model_api.py` - 完整公开详情模型响应和错误映射。
- Modify: `services/shop_catalog/ugc.py` - Q&A 商品归属和发布读取约束。
- Modify: `services/shop_catalog/ugc_api.py` - 回答请求不再接受客户端伪造商品归属。
- Modify: `services/shop_order/review_invite.py` - 保持妥投邀请跨域幂等并补测试入口。
- Modify: `webfront/apps/shopfront/src/api/client.ts` - storefront 页面和图评请求契约。
- Modify: `webfront/apps/shopfront/src/api/hooks.ts` - storefront 查询和图评 mutation 类型。
- Modify: `webfront/apps/shopfront/src/components/content.tsx` - 模块化落地页渲染和旧内容回落。
- Modify: `webfront/apps/shopfront/src/pages/shop.tsx` - 评价表单接入图片字段。
- Modify: `backend/tests/test_promo_engine.py` - C3 全规则与资损回归。
- Modify: `backend/tests/test_shop_catalog.py` - C4/C5/C6 HTTP 集成验收。
- Modify: `backend/tests/test_review_ugc.py` - 图评、Q&A、邀请幂等验收。
- Modify: `backend/tests/test_db_boundaries.py` - 新增 storefront/UGC/捆绑模型边界约束。
- Modify: `docs/phase2/batchC-plan.md` - 将代码和测试证据写回 C3-C7 状态。

### Task 1: 建立严格收口测试基线

**Files:**
- Modify: `backend/tests/test_promo_engine.py`
- Modify: `backend/tests/test_shop_catalog.py`
- Modify: `backend/tests/test_review_ugc.py`

- [x] **Step 1: 写失败测试，锁定 C4 的真实下单行为**

新增两个场景：

```python
async def test_bundle_order_deducts_children_and_keeps_parent_order_line(client, db_session):
    # 创建 bundle parent + 两个 child，设置 parent.product_kind="bundle"
    # 下单后断言 parent 仍是 OrderItem，child stock/reserved_stock 各扣对应 qty
    # 不创建 child OrderItem，避免买家订单行模型被打爆
    response = await client.post("/v1/shop/orders", json=bundle_order_payload)
    assert response.status_code == 200
    assert parent_order_item.product_id == bundle_parent.id
    assert child_a.stock == child_a_stock_before - child_a_qty
    assert child_b.reserved_stock == child_b_reserved_before + child_b_qty

async def test_bundle_order_rolls_back_every_child_when_one_child_is_short(client, db_session):
    # 第二个 child 库存不足时断言 HTTP 409
    # parent/child 库存、Order、OrderItem、库存流水均保持下单前状态
    response = await client.post("/v1/shop/orders", json=bundle_order_payload)
    assert response.status_code == 409
    assert await count_orders(db_session, order_no_prefix="BUNDLE") == 0
    assert child_a.stock == child_a_stock_before
    assert child_b.stock == child_b_stock_before
```

- [x] **Step 2: 写失败测试，锁定 C5 前台页面契约**

在后端 API 测试中创建一个已发布 CMS 页面和两个 A/B 版本，调用 storefront 页面接口并断言：

```python
assert response.json()["modules"] == [{"type": "hero", "title": "Sale"}]
assert response.json()["theme"]["primary"] == "#123456"
assert response.json()["variant_id"] == second_response.json()["variant_id"]
```

- [x] **Step 3: 写失败测试，锁定 C6 真实入口**

覆盖以下行为：

```python
assert await create_review_with_photos(order_item_id, ["https://cdn/x.jpg"]) == 200
assert (await list_public_reviews(product_id))["reviews"][0]["photos"] == []  # pending
await publish_review(review_id)
assert (await list_public_reviews(product_id))["reviews"][0]["photos"] == ["https://cdn/x.jpg"]

assert await answer_question_without_product_id(question_id, "M") == 200
assert stored_answer.product_id == question.product_id
assert await duplicate_delivered_transition(order_id) == 1  # one invite row/event
```

- [x] **Step 4: 运行新增测试确认当前代码失败**

Run: `"/Users/feifei/MAP/.venv-test/bin/pytest" --no-cov -q tests/test_promo_engine.py tests/test_shop_catalog.py tests/test_review_ugc.py`

Expected: FAIL on bundle checkout integration, storefront page consumption, or the Q&A/photo contract before implementation changes.

### Task 2: 完成 C4 捆绑下单事务链路

**Files:**
- Modify: `services/shop_order/api.py`
- Modify: `services/shop_catalog/product_model.py`
- Modify: `backend/tests/test_product_model.py`

- [x] **Step 1: 将 bundle 定义转换为订单库存扣减计划**

在现有 `create_order` 的库存扣减前生成统一的 stock plan：普通商品保持当前 `(model, id, qty)`；bundle parent 不扣自身库存，使用 `bundle_lines_for_order` 展开 child 商品并为每个 child 生成扣减项。保留原始 `lines` 用于价格、税费和 parent `OrderItem`。

- [x] **Step 2: 复用当前原子扣减和回滚路径**

让 stock plan 进入现有 `deducted` / `_rollback_deductions` 流程，确保：

```python
if res.rowcount == 0:
    await _rollback_deductions()
    raise HTTPException(409, f"out of stock: {label}")
```

不要添加第二套库存扣减函数，也不要在订单提交后再扣 child 库存。

- [x] **Step 3: 同步 ERP 库存事件的实际 child 明细**

将 `_sync_order_stock_to_erp` 接收的扣减明细改为 stock plan；订单展示行仍使用 parent 商品，库存事件使用实际 child 商品和数量。为 `OrderItem` 增加 `bundle_components` JSON 快照和迁移 `0098`，取消/退款/订单恢复/提交后事件统一从快照展开，避免商品定义变化后回补错误或下游误认为 parent 有独立库存。

- [x] **Step 4: 补充属性、关系和详情 HTTP 断言**

确保 `get_product_model` 的详情数据经过 tenant/product 条件过滤，`product_model_api.public_product_model` 不再返回固定 `None`，而是复用公开详情路径需要的租户上下文；没有租户上下文时返回明确的 `400`，不跨租户猜测。

- [x] **Step 5: 运行 C4 测试确认通过**

Run: `"/Users/feifei/MAP/.venv-test/bin/pytest" --no-cov -q tests/test_product_model.py tests/test_shop_catalog.py tests/test_db_boundaries.py`

Expected: bundle success, shortage rollback, required attributes, relation isolation and boundary checks all PASS.

### Task 3: 完成 C5 storefront 前台链路

**Files:**
- Modify: `webfront/apps/shopfront/src/api/client.ts`
- Modify: `webfront/apps/shopfront/src/api/hooks.ts`
- Modify: `webfront/apps/shopfront/src/components/content.tsx`
- Modify: `backend/tests/test_shop_catalog.py`

- [x] **Step 1: 添加 storefront 页面客户端契约**

在 `shopApi` 增加：

```ts
getStorefrontPage: (slug: string, sessionId?: string) =>
  req<any>(`/v1/shop/storefront/pages/${encodeURIComponent(slug)}`, {
    query: { session_id: sessionId || undefined },
  })
```

在 hooks 增加按 `slug + session + lang` 缓存的 `useStorefrontPage`。

- [x] **Step 2: 将 `CmsPage` 改为 storefront 优先、旧 CMS 回落**

页面先请求 storefront page；成功时渲染 `title`、`seo_title`、`seo_description` 和模块列表；404 时继续使用现有 `useContent("cms_page")` 的 Markdown 分段渲染，保持历史页面可用。

- [x] **Step 3: 实现白名单模块渲染**

新增单一 `StorefrontModule` 渲染函数：

```tsx
switch (module.type) {
  case "hero": return <HeroModule title={module.title} imageUrl={module.image_url} />;
  case "grid": return <GridModule items={module.items} />;
  case "collection": return <CollectionModule handle={module.handle} />;
  case "html": return <SafeHtmlModule html={module.html} />;
  default: return null;
}
```

`html` 只渲染经过现有安全策略允许的内容；未知 type 不执行、不拼接为 JSX 或脚本。

- [x] **Step 4: 验证主题和 A/B 前台契约**

保留 `StorefrontTheme` 的 CSS 变量写入；页面请求携带 session id，测试同一 session 获得同一 variant，不同 session 可按桶分流。

- [x] **Step 5: 运行前端验证**

Run: `npm run typecheck --workspace @map/shopfront`

Expected: exit 0 with no TypeScript errors.

### Task 4: 完成 C6 图评、Q&A 和评价邀请链路

**Files:**
- Modify: `services/shop_catalog/ugc.py`
- Modify: `services/shop_catalog/ugc_api.py`
- Modify: `services/shop_order/review_invite.py`
- Modify: `webfront/apps/shopfront/src/api/client.ts`
- Modify: `webfront/apps/shopfront/src/api/hooks.ts`
- Modify: `webfront/apps/shopfront/src/pages/shop.tsx`
- Modify: `backend/tests/test_review_ugc.py`

- [x] **Step 1: 从问题记录推导回答商品归属**

将 `create_product_answer` 改为先按 `tenant_id + question_id` 加载问题，再使用问题的 `product_id` 创建回答；API 请求删除客户端 `product_id` 依赖，并拒绝不存在或跨租户问题。

- [x] **Step 2: 补齐前端图评 payload 类型和提交字段**

让 `shopApi.createReview` 和 `useCreateReview` 接收 `photos?: string[]`，调用 `/v1/shop/reviews` 时原样发送经过长度/非空校验的 URL 列表。现有审核前隐藏逻辑保持不变。

- [x] **Step 3: 验证 delivered 邀请幂等**

在订单状态事件测试中触发两次 delivered flush，断言 `review_invite_outbox` 和 `review.invited` 都只有一条；失败的邀请不影响订单状态提交。

- [x] **Step 4: 运行 C6 测试**

Run: `"/Users/feifei/MAP/.venv-test/bin/pytest" --no-cov -q tests/test_review_ugc.py tests/test_shop_catalog.py`

Expected: photo visibility, Q&A ownership, eligibility and invite idempotency all PASS.

### Task 5: 补齐 C3-C7 出口验收证据

**Files:**
- Modify: `backend/tests/test_promo_engine.py`
- Modify: `backend/tests/test_shop_search.py`
- Modify: `backend/tests/test_shop_catalog.py`
- Modify: `backend/tests/test_shop_funnel.py`
- Modify: `backend/tests/test_db_boundaries.py`

- [x] **Step 1: 为六种促销求值器增加完整断言**

覆盖 threshold、step、bogo、bundle、flash、member，以及自动规则先于券、exclusive、窗口过滤、租户隔离、下单行级分摊和部分退款不超退。

- [x] **Step 2: 将 C0-C2/C7 已有能力纳入统一出口测试**

统一验证搜索词落表、全文/分面/零结果、slug/id/301、社交 UA `og:title`、后端 sitemap/canonical 权威和前端静态 sitemap/robots 不抢权。

- [x] **Step 3: 验证迁移、RLS 和边界**

在测试数据库执行迁移到 `0097`，扫描新增表的 `tenant_id`、`db_bindings` 和 PostgreSQL RLS；验证 catalog/order 不出现新的禁止直接查询。

- [x] **Step 4: 运行完整 C 后端验证集**

Run: `"/Users/feifei/MAP/.venv-test/bin/pytest" --no-cov -q tests/test_promo_engine.py tests/test_product_model.py tests/test_review_ugc.py tests/test_storefront_theme.py tests/test_shop_catalog.py tests/test_shop_search.py tests/test_shop_funnel.py tests/test_db_boundaries.py`

Expected: exit 0 and no failed tests.

### Task 6: 前端生产构建和文档收口

**Files:**
- Modify: `docs/phase2/batchC-plan.md`
- Modify: `README.md` only if the C/D boundary summary is stale.

- [x] **Step 1: 运行 shopfront typecheck 和生产构建**

Run: `npm run typecheck --workspace @map/shopfront`

Expected: exit 0.

Run: `npm run build:shopfront`

Expected: Vite production build exits 0 and emits the static bundle.

- [x] **Step 2: 对照 C 批次出口验收逐项回填证据**

在 `docs/phase2/batchC-plan.md` 为 10 项出口验收补充测试文件/接口/构建命令证据；将 C3 过期的“求值器仍返回 0”改为当前实现，明确 C4-C6 的真实前台链路已验证。

- [x] **Step 3: 明确顺延项**

保留计划中明确顺延到 D/E/F 的事项，不将拖拽编辑器、20 语种 tsvector、会员主档、开放 API、agent 服务账号标记为 C 未完成。

- [x] **Step 4: 运行最终验证并检查工作区**

Run: `git status --short`

Expected: only intended C closeout files are changed.

Run: `"/Users/feifei/MAP/.venv-test/bin/pytest" --no-cov -q tests/test_promo_engine.py tests/test_product_model.py tests/test_review_ugc.py tests/test_storefront_theme.py tests/test_shop_catalog.py tests/test_shop_search.py tests/test_shop_funnel.py tests/test_db_boundaries.py`

Expected: exit 0.

Run: `npm run typecheck --workspace @map/shopfront && npm run build:shopfront`

Expected: both commands exit 0.
