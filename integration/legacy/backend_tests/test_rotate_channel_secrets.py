"""主密钥轮换脚本（二期批次 B · B6-7）。

钉住：dry-run 不写库；apply 后旧钥可退役；主密钥缺失拒绝而不是装成功；
输出与落库都不含明文。
"""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.backend.domain.commerce_order_models import PaymentChannel
from MAPstore.backend.platform_services.payment.channels import rotate_channel_secrets
from MAPstore.core.secret_box import ENVELOPE_VERSION, SecretBox, SecretBoxError

pytestmark = pytest.mark.asyncio

PLAIN = "sk_live_abcdefghijklmnop4242"


@pytest.fixture
def keys(monkeypatch):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "COMMERCE_SECRET_ENCRYPTION_KEYS", f"{new},{old}")
    return old, new


async def _seed(db, old_key: str) -> PaymentChannel:
    box = SecretBox([old_key])
    c = PaymentChannel(
        provider="stripe", display_name="Stripe", enabled=True,
        secret_ciphertext=box.encrypt(PLAIN),
        secret_masked=box.mask(PLAIN), key_version="v1")
    db.add(c)
    await db.flush()
    return c


async def test_dry_run_does_not_rewrite(db_session, keys):
    old, new = keys
    row = await _seed(db_session, old)
    before = row.secret_ciphertext
    report = await rotate_channel_secrets(db_session, apply=False)
    assert report["dry_run"] is True
    assert report["would_rotate"] == 1
    assert report["rotated"] == 0
    assert row.secret_ciphertext == before
    assert PLAIN not in str(report)


async def test_apply_rolls_ciphertext_onto_new_key(db_session, keys):
    old, new = keys
    row = await _seed(db_session, old)
    report = await rotate_channel_secrets(db_session, apply=True)
    assert report["rotated"] == 1
    await db_session.refresh(row)
    # 新钥单独就能解开；旧钥可以退役
    assert SecretBox([new]).decrypt(row.secret_ciphertext) == PLAIN
    with pytest.raises(SecretBoxError):
        SecretBox([old]).decrypt(row.secret_ciphertext)
    assert row.key_version == ENVELOPE_VERSION
    assert PLAIN not in row.secret_ciphertext


async def test_missing_master_key_refuses(db_session, monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_SECRET_ENCRYPTION_KEYS", "")
    with pytest.raises(SecretBoxError, match="refusing to store"):
        await rotate_channel_secrets(db_session, apply=True)
