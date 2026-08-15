"""支付通道配置的启动自检（二期批次 B · B6-4，batchB-plan §8.2）。

规则：**存在启用通道且存了密文，但主密钥缺失 → 生产环境启动即失败**。
不这么做的后果是：配置坏了没人知道，直到第一笔真实订单在结算时炸掉，
商户先于运维发现故障。非生产环境降级为 warning——本地起服务不该被
一条没配的 env 卡死。

B6-5 的通道加载/选路也放这里，与自检共用「读通道表」这一个关注点。
"""
from __future__ import annotations

import logging

from sqlalchemy import select

from app.config import settings
from app.domain.models import PaymentChannel
from app.infra.db import session_for
from app.infra.db_bindings import ORDER
from app.security.secret_box import get_secret_box

log = logging.getLogger("payment.channels")


async def startup_self_check() -> None:
    """启用通道的密文必须解得开——至少主密钥得在。

    表还没迁移出来（升级窗口内先起服务后跑迁移的部署）不算失败：
    自检对象是「配置自相矛盾」，不是「还没配置」。
    """
    try:
        async with session_for(ORDER) as db:
            providers = (await db.scalars(
                select(PaymentChannel.provider).where(
                    PaymentChannel.enabled.is_(True),
                    PaymentChannel.secret_ciphertext != ""))).all()
    except Exception:  # noqa: BLE001 - 表缺失/库未就绪，自检让位给迁移
        log.debug("payment channel self-check skipped (table not ready)")
        return
    if not providers:
        return
    # 坏配置（格式非法）会在这里直接抛 SecretBoxError——比 None 更糟，
    # 同样不该带病启动。
    if get_secret_box() is not None:
        return
    msg = (f"payment channels {sorted(providers)} are enabled with stored "
           "secrets, but SECRET_ENCRYPTION_KEYS is not configured — "
           "checkout/refund on these channels would fail at the first order")
    if settings.ENV == "production":
        raise RuntimeError(msg)
    log.warning("%s (non-production: continuing)", msg)
