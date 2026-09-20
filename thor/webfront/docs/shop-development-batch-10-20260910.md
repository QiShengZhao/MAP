# 第十批：结账与支付跳转的商家行为归属

## 目标

补齐 T15 begin_checkout 和 payment_redirect 的可信商家归属。它们是买家主动同意后的行为计数，不是付款成功或营收依据；支付与退款仍使用订单服务的提供方确认事实。

## 现状与实施

- 现有 begin_checkout 在页面挂载时上报，缺少可由 Catalog 解析的商品集合。
- 现有 payment_redirect 只传订单号，不能据此授权任意订单归属。
- 前端补齐当前真实结账商品集合和同意后的当前动作去重，不缓存回放历史；服务端核验同一营业商家。
- 订单服务为真实订单响应签发短期、用途受限的跳转分析凭据；不能使用裸订单号、客户端 seller 或泄露 guest/JWT 凭据来授予分析归属。
- 复用 0198 的不可变商家归属列，保留幂等、同意、环境、UTC 窗口和 RLS 边界。

## Codex 提示词

实现 begin_checkout/payment_redirect 的商家归属闭环。开始结账从有界真实商品集合经 Catalog 和 Platform 校验同一营业商家；空、未知或跨商家集合不得伪造归属。支付跳转由订单服务签发短期且仅用于该事件的签名凭据，校验订单、用途、签名和有效期；凭据不持久化进浏览器分析存储或事件内容，不用于读订单或执行支付。所有采集必须通过已有服务端同意 receipt，重复事件不增加计数。前端确认当前数据与同意后仅发当前动作，不补采历史、不阻断支付导航。浏览器跳转不得改订单 paid_at/退款/GMV。使用真实隔离服务验收，明确区分实际浏览器事件、数据库证明和外部支付提供方验收，不用伪服务冒充真实扣款。同步 README，ERP 仅桌面网页版，不提交推送或部署。

## 分工与状态

Terra 后端负责权威解析、受限凭据及聚合；Terra 前端负责准确发送与当前动作门控；Terra 验收负责真实服务脚本及凭据攻击边界。主线程负责接口协调、证据和文档。

状态：开发进行中。两个阶段仍不能按“已完成”记录，直到实现和相应真实验收具备证据；本批不代表全部 T15 或开发规划完成。

## 前端子任务结果

begin_checkout 已改为等待当前选中结账分组通过真实 cart review 且同意确认后发一次，上报去重 product_ids 与 variants 产品/SKU 对（最多 50）；不发送金额或商家归属。payment_redirect 在 createOrder 返回且跳转前，使用实际 Order id 和 analytics_redirect_token，keepalive 且不阻断导航；未知同意或缺凭据不采集，令牌不进入 meta/context/日志/持久存储。

前端 track、analytics-v1、consent、最小化、pending-checkout 契约及 Shopfront typecheck/build 均退出 0。上述是前端传输/状态契约证据，未作为后端或真实浏览器商家聚合通过结论。真实验收脚本等待后端 proof TTL/接口及可用下单前置条件。

## 后端与 PostgreSQL 证据

后端已实现单店有界商品集合归属和订单专用 proof。真实 POST /v1/shop/orders 成功且 checkout_url 非空时返回 analytics_redirect_token 与 analytics_redirect_idempotency_key；HMAC-SHA256 凭据绑定 purpose=payment_redirect、order_id、seller 与幂等键，TTL 300 秒。前端必须使用服务端提供的幂等键，不另造随机键。无 proof、伪造、过期或绑定不匹配时不写事件。

Terra 首轮后端 9 项通过，唯一失败为临时 PostgreSQL 停止导致连接拒绝，尚未执行 RLS 断言。主线程恢复临时实例后单独运行 test_merchant_behavior_rls.py，1 项通过、退出 0。该结果扩展证明新两阶段的商家过滤与 scope 恢复；不等同于外部支付提供方验收。

人工种入的隔离 Order 配合真实签发函数只能证明服务层 proof 校验，不能称为真实下单、浏览器提交或 provider 支付成功。真实浏览器与下单前置条件仍待完成。

前端最终绑定键集成完成：支付跳转的顶层 idempotency_key 使用 created.analytics_redirect_idempotency_key，仅此事件允许服务端键覆盖；缺订单实际 id、令牌或服务端键均不发事件，不阻断真实跳转。相关契约、类型检查和构建再次退出 0。真实组结账入口点击购物车抽屉中的“结算这一组”按钮，并校验实际跳转 URL 的 group，不猜测分组键。

## 本轮回归与浏览器失败

- 统一回归报告 `/tmp/map-shop-frontend-regression-20260910-b10.json`：退出 1，6/15 组完成。报价 DOM 断言虽打印通过，但 JSDOM 的 global.window 与 Node 原生 BroadcastChannel 组合导致残留句柄，命令超时；不能计作整组通过。
- 结账浏览器证据 `/tmp/map-merchant-checkout-acceptance/evidence.json`：首项商家 scope 区分通过，随后脚本先 goto /cart 再寻找抽屉分组链接而超时。未到达真实 begin_checkout 或后续 proof 检查。
- 已请求修复 window.BroadcastChannel 来源守卫，并直接从真实加购抽屉点击其分组结账链接；保留所有测试标准。

## 进一步复验结果

window.BroadcastChannel 来源修复后统一前端回归退出 0，15/15 组通过，报告 `/tmp/map-shop-frontend-regression-20260910-b10-fixed.json`。真实 DOM 确认抽屉入口是“结算这一组”按钮，脚本已修正同一定位问题并从实际 URL 校验分组键。

真实开始结账前 7 项通过（同意门控、商家归属、金额不变、混店/空集合排除）。幂等用例失败后单独以真实接口确认：相同 key 的首发、相同重试、变为同店合法 [A1,A2] 均返回 204；合法内容变更未得到期望 409。混店本身按无效归属 no-op 204，应与合法冲突分开测试。已请求修复商品/变体集合的幂等绑定，尚未宣称结账闭环通过。

用户已明确批准修复商品/变体集合的幂等绑定并继续验收。后端修复与真实浏览器用例调整并行进行：同店合法集合变化必须返回 409，混店请求维持独立的不采集检查，不降低原有验收门槛。

## 幂等修复后的复验与脚本诊断

- 后端将规范化 product_ids 和 checkout_items 纳入 CommerceSignal payload/fingerprint；前端同步采用 checkout_items，派生一致的 product_ids。后端定向 9 项通过，前端传输/同意/最小化/结账契约、类型检查及构建通过。
- 真实服务脚本本轮退出 1，前 9 项通过。日志：`/tmp/map-merchant-checkout-idempotency.log`。合法同店商品集合变更已返回 409，支付跳转 proof 接受一次、重复不增计数。
- 第 10 项失败原因为脚本比较 redirectRow.seller 与 merchantA.tenant_id，但实际登录接口响应仅包含 access_token、refresh_token、token、token_type、expires_in、tenants，不存在顶层 tenant_id。应使用已经通过认证取得的商家漏斗 tenant_id 作为预期归属，不删除归属断言。
- 定向 SQLite 查询确认 payment_redirect 行 source_version=shopfront:merchant-consent-v2、event_version=2、consent=granted，meta 为有效 JSON 且不含 analytics_redirect_token 字段。没有输出令牌原值。该查询用于定位失败，不替代后续完整验收。
- 脚本归属断言尚未修正，后续攻击边界与 ERP 页面检查仍未完成。凭据仍仅为隔离订单的服务层证据，不代表实际支付提供方交付。

## 商家归属断言修正后的结果

用户确认后，脚本使用 afterRedirectA.tenant_id 作为已认证商家归属依据；真实服务重新启动并签发新凭据。Playwright 前 12 项通过，退出 1，失败在过期 proof 用例。诊断确认过期 proof 与先前有效 proof 的 order_id、幂等键均相同，因此“该键无行”的断言与前置成功提交冲突。拟将过期检查前移至有效 proof 首次提交之前，保持无行及计数不变断言，待用户确认后修正。未宣称过期边界通过，后续撤回和 ERP 页面验收仍未完成。

## 本轮最终本地验收（替代上文阶段性失败状态）

过期 proof 在任何有效 proof 提交前执行，先确认键无记录，保留 204、无行、漏斗计数不变断言。ERP 展示检查的第二处错误 tenant_id 来源同样改为已认证漏斗返回值。

完整真实隔离服务 Playwright 退出 0，16/16 项通过。证据 `/tmp/map-merchant-checkout-acceptance/evidence.json`，日志 `/tmp/map-merchant-checkout-final.log`。截图 `/tmp/map-merchant-checkout-acceptance/merchant-a-checkout-stages.png` 已查看，ERP 为桌面网页版，支付已确认保持 0。该结果包含实际买家开始结账、服务层 proof 安全边界与商家 ERP 展示；不包含真实 provider 下单/托管支付/回调，不能宣称整个交易或 T15 完成。

统一前端 runner 已补齐五个分析及结账契约，实际 `npm run verify:shop-development` 20/20 组通过，退出 0。源码契约及构建证据与上述真实服务证据分别记录，未相互替代。本轮无新增提交、推送或部署。
