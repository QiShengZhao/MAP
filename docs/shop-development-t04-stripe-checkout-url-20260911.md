# T04 Stripe Checkout URL 边界记录（2026-09-11）

## 结论

Stripe Checkout 适配层不再把“以 `https://` 开头”当作可信收银台地址。对 Stripe API 返回的 `session.url` 使用严格 URL 解析，并只接受官方托管 Checkout 的稳定形状：

`https://checkout.stripe.com/c/pay/cs_...`

允许 Stripe 官方返回中用于前端状态的 fragment；拒绝 query（包括空 query），因为当前项目的 Checkout Session URL 契约不需要 query 参数。`cs_` 后的 test/live 会话标识使用通用安全字符校验，不硬编码 `cs_test_`，避免误伤生产会话。

## 拒绝边界

- 空值、空白包裹值和控制字符
- 非 `https` scheme
- userinfo，例如 `https://user:password@checkout.stripe.com/...`
- 任意域名、相似后缀域名，例如 `evil.example` 和 `checkout.stripe.com.evil`
- 端口，包括默认的 `:443`
- query 或空 query
- 非 `/c/pay/cs_...` 的 path、缺少会话 ID、额外 path segment 和编码路径分隔符
- 当前未建模的 Stripe Custom Domain

## 验收

对应 provider 测试覆盖官方 test-mode URL（含官方示例形状的 fragment）、空 URL、恶意域名、相似后缀域名、userinfo、端口、query、非法 path 及非 HTTPS。测试使用隔离的 Stripe client 注入响应，不创建真实支付、不部署、不使用 Git。

官方依据：Stripe Checkout Session API 将 hosted Session URL 描述为 `checkout.stripe.com`，官方创建 Session 示例采用 `/c/pay/cs_test_...`，并可能包含 fragment；Custom Domains 是独立的付费能力。当前项目没有已验证自定义域名配置模型，因此适配器继续 fail-closed。

聚焦命令：

```bash
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_payment_provider.py
```

本记录不代表真实 Stripe 凭据、支付、退款或生产部署已验证。
