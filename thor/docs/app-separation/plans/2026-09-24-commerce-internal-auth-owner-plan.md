# Commerce 内部售后 RPC 签名归属实施计划

> 按已批准的完全拆分设计在当前 `main` 执行；仅迁移 Commerce→Commerce 内部 RPC 签名实现，不改变人类身份权威。

**目标：** ERP→Order 售后操作的签名生成与验证代码归 Commerce，Commerce 镜像不再复制 Thor 的内部签名模块。

**架构：** 将原 `thor.platform.infra.internal_service_auth` 迁到 `MAPstore.runtime.internal_service_auth`，两个 Commerce 服务与测试统一导入新模块；签名 canonical payload、HMAC 与时间窗保持兼容。评审发现原 nonce 仅进程内去重，不符合 Order 双副本部署，因此在本切片补充共享 Redis 原子去重与故障拒绝。暂仍用 `thor_platform.config` 的 `INTERNAL_TOKEN` 和 Redis 客户端，后续内核/密钥配置拆分单独验收。

**技术：** FastAPI、HMAC-SHA256、pytest、Dockerfile。

## Task 1：测试先行

1. 新增所有权测试：导入 `MAPstore.runtime.internal_service_auth`；Commerce 镜像显式 COPY `MAPstore/runtime` 且不能 COPY `thor/platform/infra/internal_service_auth.py`；原 Thor 源文件不存在。
2. 运行该测试，确认因新模块缺失和旧 COPY 而失败。

## Task 2：归属迁移

1. 移动原签名模块至 `MAPstore/runtime/internal_service_auth.py`，保持验证逻辑不变。
2. `shop_order/erp_internal_api.py`、`shop_erp/order_client.py` 与对应现有安全回归改为 Commerce 路径；Dockerfile 移除 Thor 源文件 COPY。
3. 跑新测试和 `test_t14_internal_after_sales_auth.py`、退货/退款相关回归，确认 HMAC、重放和授权语义未变。

## Task 2a：双副本重放漏洞收口（独立评审追加）

1. 用 ASGI 回归测试证明清空本地 nonce 映射后旧实现接受相同签名。
2. 验证 nonce 的 Redis `SET NX` 原子消费与两倍时钟容差 TTL；Redis 不可用时 503，不回退内存。
3. 重新运行售后安全回归，并将仍共享 Redis 客户端的限制写入 README。

## Task 3：交付事实

1. 更新根 `README.md` 与 Commerce README、进度/发现。
2. 跑严格边界计数、Compose 解析和 `git diff --check`，只陈述真实验证范围；不得宣称身份已独立。
