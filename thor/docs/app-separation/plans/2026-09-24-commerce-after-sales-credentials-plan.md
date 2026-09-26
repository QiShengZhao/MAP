# Commerce 售后 RPC 专属凭据实施计划

> 按已批准的 Thor/Commerce 完全拆分设计，在用户指定的当前 `main` 工作区执行；本切片不修改旧 Shop 网关或其他内部 RPC。

**Goal:** ERP→Order 售后签名与重放存储改用 Commerce 专属 HMAC 密钥和 Redis URL，不回退 Thor 的 `INTERNAL_TOKEN`/`REDIS_URL`。

**Architecture:** 在 `MAPstore/core/after_sales_security.py` 放仅从 `COMMERCE_AFTER_SALES_HMAC_KEY` 与 `COMMERCE_AFTER_SALES_REPLAY_REDIS_URL` 读取的 fail-closed 解析器与懒 Redis 客户端。签名模块改用该接口；旧 `X-Internal-Token` 路由门禁暂保留并在文档标明，待 Commerce 全部内部服务身份统一迁移再移除。

**Tech Stack:** Python 3.12、FastAPI、redis.asyncio、fakeredis、pytest、Docker Compose、K8s YAML。

---

### Task 1: 先锁定独立密钥行为

**Files:** `MAPstore/tests/test_after_sales_credentials.py`、`MAPstore/runtime/internal_service_auth.py`、`MAPstore/core/after_sales_security.py`

- [x] 测试：仅设置旧 `INTERNAL_TOKEN` 时，`build_internal_context_headers(...)` 拒绝；设置 32 字节以上 `COMMERCE_AFTER_SALES_HMAC_KEY` 时可签发，且旧 token 无法伪造相同签名。
- [x] 先跑新测试；旧实现接受旧 token，测试如预期失败。
- [x] 实现：`signing_key()` 只读 Commerce 环境变量并拒绝空值/短值/与旧 token 相等；签发和验签都调用它。补非 ASCII 密钥回归，避免比较时抛 `TypeError`。
- [x] 重跑同一测试；通过。

### Task 2: 先锁定独立重放存储行为

**Files:** `MAPstore/tests/test_after_sales_credentials.py`、`MAPstore/core/after_sales_security.py`、`MAPstore/runtime/internal_service_auth.py`、`backend/tests/conftest.py`

- [x] 测试：未设置 `COMMERCE_AFTER_SALES_REPLAY_REDIS_URL` 时，即使 `REDIS_URL` 存在，验签返回 503；有效 URL 创建 Commerce 自有 Redis 客户端；Redis 不可达时沿用已有 503 测试。
- [x] 先跑新测试；旧共享 `get_redis()` 如预期导致失败。
- [x] 实现：重放存储只从专属 URL 创建懒异步客户端，拒绝空值/非 redis(s) URL/无效 DB 路径，错误不暴露凭据；验签改用它。测试 fixture 明确注入 Commerce 测试密钥/伪 Redis。
- [x] 跑新测试、`MAPstore/tests/test_internal_service_replay.py` 与 T14 售后回归；通过。

### Task 3: 接线与验证

**Files:** `docker-compose.shop.yml`、`MAPstore/deploy/k8s-shop.yaml`、`MAPstore/.env.example`、`README.md`、`MAPstore/README.md`、拆分进度文档。

- [x] Compose 的 ERP/Order 分别注入 `COMMERCE_AFTER_SALES_HMAC_KEY`；仅 Order 注入 `COMMERCE_AFTER_SALES_REPLAY_REDIS_URL`。K8s 两个服务从各自 Secret 取同名 HMAC 值，Order 从自己的 Secret 取重放 Redis URL；环境样例明确本地值与生产专属凭据要求。
- [x] 测试 Compose/K8s 契约：缺少专属配置不得用旧变量回退；两套 Compose 用配置解析占位值 `config --quiet` 通过；售后/部署回归及严格边界扫描结果见进度记录。严格扫描仍失败，不等于全体系完成。
- [x] README 与进度如实说明旧 `X-Internal-Token`/共享身份仍未拆除、Docker/真实 Redis 集群未验证，不提交或推送未完成的整体拆分。

### 复核追加：两处高风险遗漏

- [x] 复核发现直接退款 `POST /internal/orders/{order_id}/refund` 仍只验证旧令牌。先写旧令牌可走到 404 的失败测试，再为该 RPC 增加 v2 签名字段 `X-Internal-Amount-Cents`，将金额连同操作人、租户、方法和订单路径绑定到 HMAC；Order 对请求金额、租户做二次校验。ERP 调用方传入已认证操作人。旧 `platform-admin/orders/{id}/refund` 仅有共享令牌且外层平台已禁用此写口，因此在 Order 适配器中也显式 403，防止内部旁路。原有其他售后决策 v1 签名保持兼容。
- [x] 复核发现专属 Redis URL 可被误填为共享 `REDIS_URL`。先写同逻辑 DB 的失败测试，再拒绝主机/端口/DB 相同的目标（不因不同密码而放行）；开发环境的同实例不同 DB 仍允许。生产 Redis ACL 的真实隔离无法由 URL 静态检查证明，仍需环境验收。
