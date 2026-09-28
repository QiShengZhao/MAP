"""支付通道配置：启动自检 · 选路 · 密钥轮换（二期批次 B · B6-4/5/7）。

选路三级回落（batchB-plan §8.4）——**任一级都不返回未配置的通道**：

1. 订单已绑定 ``name``（退款/继续支付必须打回原收单方，停用也不换家）
2. 按下单国家/币种匹配**启用**通道，priority 小者先
3. 默认通道（启用且 countries 为空）或 env 里的 Stripe

解密失败只把该行 ``last_error`` 写上并跳过，不把下单主路径带崩。
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from MAPstore.core.config import settings
from MAPstore.backend.domain.commerce_order_models import PaymentChannel
from MAPstore.core.database import session_for
from MAPstore.core.db_bindings import ORDER
from MAPstore.core.secret_box import (ENVELOPE_VERSION, SecretBoxError,
                                      get_secret_box, require_secret_box)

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
           "secrets, but COMMERCE_SECRET_ENCRYPTION_KEYS is not configured — "
           "checkout/refund on these channels would fail at the first order")
    if settings.ENV == "production":
        raise RuntimeError(msg)
    log.warning("%s (non-production: continuing)", msg)


def _matches(row: PaymentChannel, country: str, currency: str) -> bool:
    """空列表 = 不限。国家/币种都按 ISO 大写比。"""
    countries = [c.upper() for c in (row.countries or [])]
    currencies = [c.upper() for c in (row.currencies or [])]
    if countries and country and country not in countries:
        return False
    if currencies and currency and currency not in currencies:
        return False
    return True


def _decrypt_secret(row: PaymentChannel) -> str:
    """解出明文；解不开把原因写进 ``last_error`` 并返回空串。

    空串让调用方把这条通道当成「未配置」跳过——绝不能把解密异常抛到下单。
    """
    if not row.secret_ciphertext:
        return ""
    try:
        box = get_secret_box()
    except SecretBoxError as e:
        row.last_error = str(e)[:500]
        return ""
    if box is None:
        row.last_error = "COMMERCE_SECRET_ENCRYPTION_KEYS is not configured"
        return ""
    try:
        secret = box.decrypt(row.secret_ciphertext)
    except SecretBoxError as e:
        row.last_error = str(e)[:500]
        return ""
    row.last_error = ""
    return secret


def _instantiate(name: str, secret: str = ""):
    from MAPstore.backend.platform_services.payment import instantiate_provider
    return instantiate_provider(name, secret=secret)


async def _row_by_name(db: AsyncSession, name: str) -> PaymentChannel | None:
    return await db.scalar(select(PaymentChannel).where(
        PaymentChannel.provider == (name or "").lower()))


async def _enabled_rows(db: AsyncSession) -> list[PaymentChannel]:
    rows = (await db.scalars(
        select(PaymentChannel).where(PaymentChannel.enabled.is_(True))
        .order_by(PaymentChannel.priority, PaymentChannel.provider))).all()
    return list(rows)


def _usable(inst) -> bool:
    return inst is not None and inst.available() and inst.provider != "stub"


async def get_payment_provider(db: AsyncSession | None, name: str = "",
                               *, country: str = "",
                               currency: str = ""):
    """加载通道配置、解密密钥、按三级回落选路。

    ``name`` 有值 = 订单已绑定收单方：只给这一家（停用也给），绝不换家。
    ``name`` 空 = 新下单选路：国家匹配 → 默认通道 → env Stripe。
    """
    country_u = (country or "").strip().upper()
    currency_u = (currency or "").strip().upper()
    name = (name or "").strip().lower()

    if name:
        inst = await _hydrate_named(db, name)
        if _usable(inst):
            return inst
        # 绑定了但现在不可用：仍返回这家的实例（available=False），
        # 调用方据此 502，而不是默默改打另一家。
        return inst or _instantiate(name)

    if db is not None:
        for row in await _enabled_rows(db):
            if not _matches(row, country_u, currency_u):
                continue
            inst = _hydrate_row(row)
            if _usable(inst):
                return inst
        # 默认通道：启用、国家不限（空列表）
        for row in await _enabled_rows(db):
            if row.countries:
                continue
            inst = _hydrate_row(row)
            if _usable(inst):
                return inst

    env = _instantiate("stripe")
    if _usable(env):
        return env
    return _instantiate("")


async def _hydrate_named(db: AsyncSession | None, name: str):
    if db is None:
        return _instantiate(name)
    row = await _row_by_name(db, name)
    if row is None:
        return _instantiate(name)
    return _hydrate_row(row)


def _hydrate_row(row: PaymentChannel):
    secret = _decrypt_secret(row)
    return _instantiate(row.provider, secret=secret)


async def rotate_channel_secrets(db: AsyncSession, *, apply: bool = False
                                 ) -> dict:
    """把所有通道密文滚到当前主密钥（B6-7）。

    默认 dry-run：只报告会改几行，不写库。``apply=True`` 才落盘。
    主密钥未配置直接抛 ``SecretBoxError``——拒绝在没钥匙时装成轮换成功。
    """
    box = require_secret_box()
    rows = (await db.scalars(
        select(PaymentChannel).where(
            PaymentChannel.secret_ciphertext != ""))).all()
    would, changed, failed = 0, 0, []
    for row in rows:
        would += 1
        try:
            new_ct = box.reencrypt(row.secret_ciphertext)
        except SecretBoxError as e:
            failed.append({"provider": row.provider, "error": str(e)[:200]})
            continue
        if not apply:
            continue
        row.secret_ciphertext = new_ct
        row.key_version = ENVELOPE_VERSION
        changed += 1
    if apply:
        await db.commit()
    return {"would_rotate": would, "rotated": changed,
            "dry_run": not apply, "failed": failed}
