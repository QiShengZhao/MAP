# 云途（YunExpress）沙盒联调说明

日期：2026-09-08 · 状态：**同单支付、验签重投、S1002 运单/PDF/预报、全额退款已验证；生产域名已部署，供应商配置仍为沙盒**

本文记录 MAP 当前的云途接入边界。它不是生产账号开通证明，也不授权在没有真实承运商回执时伪造运单、面单或轨迹。

## 1. 沙盒配置

云途 OpenAPI 沙盒根地址为：

```text
https://openapi-sbx.yunexpress.cn
```

`shop-erp` 使用以下四个运行时变量完成产品探针、建单、面单和取消；
`shop-order` 接收同一组变量，仅用于 owner-side 云途轨迹轮询和
`Shipment`/`TrackingEvent` 持久化。三项凭据只能由服务端密钥管理注入，不能进入
ERP 承运商主数据、前端构建参数、浏览器存储、Git 或日志。

| 变量 | 用途 | 是否敏感 |
|---|---|---|
| `YUNEXPRESS_APP_ID` | 云途应用标识 | 是 |
| `YUNEXPRESS_APP_SECRET` | OAuth 与业务请求 HMAC 密钥 | 是 |
| `YUNEXPRESS_SOURCE_KEY` | 云途用户中心的 sourceKey | 是 |
| `YUNEXPRESS_API_BASE` | API 根地址；沙盒默认值如上 | 否（但必须受环境白名单约束） |

`sourceKey` 不是客户编号（例如 `DEV...`），也不是旧配置中的
`CUSTOMER_CODE`；不能用客户编号替代。仓库的 `.env.example`、
`.env.production.example`、`backend/app/config.py` 和 `docker-compose.yml`
均使用上述四项。电商服务的 Compose 定义显式把它们注入 `shop-erp` 与
`shop-order`，不会传给 Catalog、Support 或浏览器；生产部署应使用外置、权限
`0600` 的密钥文件。

## 2. OAuth 事实

Token 地址是：

```text
POST {YUNEXPRESS_API_BASE}/openapi/oauth2/token
Content-Type: application/json
```

请求体字段为 `grantType=client_credentials`、`appId`、`appSecret`、`sourceKey`。返回成功响应至少应包含 `accessToken` 和 `expiresIn`；当前沙盒验收记录为 HTTP 200，`expiresIn` 为 7200 秒。Token 只在服务端内存/受控缓存中使用，任何健康检查、前端接口和日志都必须脱敏。

## 3. 业务请求签名

云途业务 API 使用 `appSecret` 对规范化字符串做 HMAC-SHA256，输出原始摘要后 Base64（不是十六进制字符串）：

```text
canonical = body=<exact-body>&date=<unix-ms>&method=<UPPERCASE>&uri=<request-uri>
sign = Base64(HMAC-SHA256(key=YUNEXPRESS_APP_SECRET, message=canonical))
```

约束：

- `body` 必须是实际发送的原始 JSON 字符串；GET 的 body 为空。
- `date` 使用毫秒时间戳，并与 `date` 请求头完全一致。
- GET 的 `uri` 保留查询串；POST 的 `uri` 使用请求路径。方法名大写。
- 业务请求携带 `token`（OAuth access token）、`date`、`sign`，并按接口要求设置 `Content-Type`/`Accept-Language`。
- 不排序、重编码或重新序列化已签名 body；签名前后的字节必须相同。

签名失败、时间偏差、Token 过期或环境不匹配时，服务端应返回失败；客户端不得降级为无签名请求或假成功。

## 4. 只读验收门禁

只读探针包含以下两步；这是探针范围，不限制用户已授权的独立沙盒交易联调：

1. 调用 OAuth token 接口，确认 HTTP 200、响应含非空 `accessToken`/`expiresIn`；不得打印 token 或完整响应。
2. 使用该 token + 签名调用 `/v1/basic-data/countries/getlist` 国家/地区列表接口，确认 HTTP 200 和合法列表；当前验收记录返回 272 条。不得创建运单、扣费或请求生产域名。

命令行验收只能从外置密钥文件或 secret manager 读取变量，禁止把真实值写入命令行、shell history、CI 输出或 `set -x` 日志。示例中的路径和占位符不可替换成聊天中粘贴的 secret：

```bash
set +x
YUN_ENV=/run/secrets/yunexpress-sandbox.env
test -r "$YUN_ENV"
docker compose --env-file "$YUN_ENV" config --quiet
# 由受控 YunExpress client 执行 OAuth + 只读国家列表检查；输出仅 status/count，禁止输出 body/token/sign。
```

## 5. ERP 履约状态边界

商城下单成功只产生已支付订单；它不等于物流下单成功。ERP 的可信状态链为：

```text
已支付订单 → ERP 待履约 → 承运商/产品/目的国门禁 → 批次
→ 云途自动下单或手工真实运单号 → 云途回执/面单
→ 轨迹轮询 → Order shipment 与订单状态回写
```

- 云途承运商必须启用、配置非敏感 `service_code`，并通过服务端 `booking_ready`/`eligible` 检查；产品为 0、未绑定、凭据缺失或目的国不支持时，自动下单不可启用，页面必须显示明确原因。
- 自动下单使用显式的 `POST /v1/erp/fulfillment/batches/{id}/yunexpress-book`，允许操作者不填 `tracking_no`。云途返回真实运单号并写入不可变 receipt 后，对应批次/行才进入 `booked`；多票部分失败会保留 `booking_partial` 或 `booking_failed`，任一情形都不得提示“已发货”。普通 `/ship` 路由仍只接受手工填写的真实运单号，或已建单 receipt 中的相同真实运单号。
- 手动承运商及未通过自动门禁的云途记录仍必须填写承运商签发的真实运单号；系统不得用批次号、订单号或内部 ID 拼接伪运单。
- 只有服务端收到真实回执并持久化运单号/面单地址后，ERP 才能展示面单入口；轨迹状态和事件必须来自承运商/既有轨迹 provider，不能由前端推断。
- ERP 页面只展示连接状态、产品代码/名称、绑定状态、下单状态、面单地址和轨迹摘要，不展示任何 secret、access token 或签名原文。

产品与履约接口的脱敏响应约定如下：

| 目的 | 方法 | 路径 | 关键响应 |
|---|---|---|---|
| 连接可用性 | GET | `/v1/erp/carriers/availability` | `booking_ready`、`eligible`、`reason` |
| 云途只读探针 | GET | `/v1/erp/carriers/yunexpress/readiness` | `ok`、`configured`、`status`；会实际校验目的国服务产品目录，目录 404/空结果/客户端缺失分别 fail-closed；永不返回凭据 |
| 产品列表/同步 | GET | `/v1/erp/carriers/yunexpress/products` | 每次从云途读取产品代码/名称；永不返回原始响应 |
| 批次下单 | POST | `/v1/erp/fulfillment/batches/{id}/yunexpress-book` | 成功为 `booked` 与承运商真实运单号；部分/全部失败分别持久化为 `booking_partial`/`booking_failed` |
| 批次详情 | GET | `/v1/erp/fulfillment/batches/{id}` | `booking_status`、`label_url`、`tracking_status`、`tracking_events`（若已回写） |

云途客户端使用的只读/履约 API 路径为：产品 `/v1/basic-data/products/getlist`、创建运单 `/v1/order/package/create`、订单信息 `/v1/order/info/get`、面单 `/v1/order/label/get`、取消 `/v1/order/cancel`、轨迹 `/v1/track-service/info/get`。产品、建单、订单信息、面单和取消只从 `shop-erp` 发出；`shop-order` 只使用轨迹接口并持久化买家运单事件。原始响应不得直接返回浏览器。

## 6. 进入生产前的换环境门禁

生产不是只改 URL：必须同时完成云途生产账号/权限批准、生产 `appId`/`appSecret`/`sourceKey`、服务产品绑定、发件人资料、目的国白名单、报关品名/材质/数量/金额/币种、包裹重量尺寸和退件规则确认。生产根地址使用云途正式域名 `https://openapi.yunexpress.cn`，并在受控配置变更中切换。

启用真实履约前应配置对应的正式凭据；不得混用环境或把沙盒 Token 带到正式供应商接口。生产域名上的沙盒验收不等于启用真实履约。切换后先运行只读 OAuth/国家列表 smoke，再以云途批准的测试资料创建一票可追踪的生产前验证单；未取得真实运单与面单回执前保持自动发货关闭。任何一项门禁失败都应 fail closed，并保留旧环境回滚路径。


## 7. 2026-09-08 故障复查与真实证据采集

官方文档：[云途 API 字典](https://open.yunexpress.cn/openApi/doc?type=dict&category=47&classify=1)，
基础服务 → 基础信息 → 查询物流产品，更新时间 2025-12-25。
文档明确 `country_code` 是可选目的国二字码，空值查询全部产品；当前实现的路径和参数正确。
生产主机只读复查 OAuth/国家列表/产品目录成功，US 目录解析 591 项，完整探针 `ready`。
先前 503 本轮未重现，不能仅凭恢复确定服务商内部故障根因。

客户端仅为 GET 的传输错误与 502/503/504 增加一次有界重试；每次在 Token 获取后重新
生成时间戳和签名。POST 永不自动重试；持续失败保持 fail-closed。

完整交易验收使用用户已授权的沙盒测试资料、商品快照和官方沙盒物流产品，在商城的测试支付
环境完成真实 Checkout，通过正式 webhook 入口收取供应商签名回调；对同一支付事件进行
供应商重投，确认 Order 记录重复投递且没有重复扣库存/记账。然后通过 ERP 真实建单，
获取面单、运单与真实轨迹，完成同一订单的全额退款并等待退款回调。不能用模拟事件或
自行生成签名替代供应商的实际回调，测试地址与申报必须明确属于沙盒，商品重量使用实际目录快照；不得伪造供应商扫描轨迹。

已完成上述流程后，由受控发布进程注入原有 Stripe/云途环境变量、
`SHOP_BASE_URL`、`COMMERCE_DELIVERY_E2E_MODE`，以及具有证据读取权限的
`ORDER_DATABASE_ADMIN_URL` 与 `ERP_DATABASE_ADMIN_URL`。命令中不放凭据：

```bash
python backend/scripts/collect_commerce_delivery_evidence.py \
  --order-id "$COMMERCE_E2E_ORDER_ID" \
  --output "$COMMERCE_DELIVERY_E2E_EVIDENCE"
python backend/scripts/verify_commerce_delivery_e2e.py \
  "$COMMERCE_DELIVERY_E2E_EVIDENCE"
bash backend/scripts/shop_release_gate.sh
```

采集器只读取已经完成的订单，未完成的验签/重复回调/退款/物流事实会阻断输出。
目前采集流程限定一笔完整退款、一票物流的最小验收订单；不自动选择或退款其他订单。
文件只含验收必要引用与轨迹，不含密钥、收件地址或原始 provider payload；按交易审计
数据保护它。完整 gate 会再次读取 Order/ERP 和两个供应商，不能复用伪造的成功声明。
采集器不等同于自动跑完交易的 runner。用户已授权直接使用沙盒测试资料，不以工作人员批准为默认前置。


## 8. 默认沙盒产品实测与面单合约纠正

官方单票寄件文档及 FAQ 指出默认沙盒渠道 `S1002`：
https://open.yunexpress.cn/openApi/doc?type=dict&category=36&classify=16&id=1659033029213650946

已在 `openapi-sbx.yunexpress.cn` 使用测试地址/申报数据创建独立接口测试单
`MAPSBX20260908A001`，回执运单 `YT2625123500101424`，随后订单查询成功。
不能把这张接口测试单移作商城订单的回执，也不表示实际寄件。

官方面单合约是 GET，参数为 `order_number`，不是 POST `waybill_number`：
https://open.yunexpress.cn/openApi/doc?type=dict&category=36&classify=15&id=1659094586882752513

已修复共享客户端。沙盒返回 PDF 对象存储地址，独立客户端下载验证成功：
55,641 字节，SHA-256 `25010e8794d3885e16802f067d300494fa917195abc9620dc04263ed21c9988c`。
仅允许官方文档及本次云途 API 返回的明确存储主机，禁止任意 URL/重定向，
不向存储发送 OAuth Token/签名，限制文件大小并校验 PDF 文件头。
当前只支持 PDF；服务商返回其他格式会明确失败，不伪装成 PDF。


## 9. 同一商城订单实测与已部署修复

订单 `SHOP-417A34E6FFC7655D21E9`（明确 `is_test`）由用户完成 Stripe 沙盒付款，
金额 USD 65.51。真实验签支付事件重投计数为 2 次投递、1 次重复、0 次负载不匹配。
同单云途 `S1002` 回执运单 `YT2625123500101432`，真实 PDF 54,624 字节，SHA-256
`df25119128dca4eead9316b4e3a2456a788f1d8c4fe4ee5f3c35106cbe1b4530`。
轨迹仅为 `ORDER_CREATION` / `Shipment information received`；没有实际揽收或物理交接。
退款 USD 65.51 成功并回补库存。部署后重新读取 Stripe、云途、Order 和 ERP，证据通过。
初次 ERP 建单使用受控 owner 维护进程与真实 RPC/供应商接口，不表述为浏览器发货验收。

沙盒批次需要 `sandbox=true`、测试订单、`sandbox_only=true` 的云途承运商及官方 sandbox
根地址；默认履约队列仍不含测试订单，测试单不能进入实际 `/ship`。该测试承运商保持禁用，
不会被自动路由选中。恢复建单仅将官方 `02039006` 视为可继续首次创建的“订单不存在”。
面单使用官方 GET，轨迹解析真实 `track_Info.track_events`，优先 UTC 时间。

Stripe 新版 `charge.refunded` 缺少内嵌退款明细时，处理器按真实 Charge 分页回查，校验
付款、币种、累计额和终态；另支持成功的 `refund.created` / `refund.updated`。原始签名
字节与哈希保留不变。历史 charge 回调的 1 次负载差异保留审计，后续正常重投已处理；
验收采用无差异的退款回执，正式公网 webhook 的新 `refund.updated` 也处理成功。
临时 webhook、路由、canary 容器和秘密文件已清理。

详见[实际发布记录](releases/20260908-marketplace-preflight.md)和
[部署后交易证据](releases/commerce-e2e-postdeploy-20260908.json)。
