"""B6-3 SecretBox：加密往返、轮换、掩码、拒绝明文兜底（batchB-plan §8.2）。"""
import pytest
from cryptography.fernet import Fernet

from thor.security.secret_box import (ENVELOPE_VERSION, SecretBox,
                                     SecretBoxError, get_secret_box,
                                     require_secret_box)


def _key() -> str:
    return Fernet.generate_key().decode()


PLAINTEXT = "sk_live_abcdefghijklmnop4242"


def test_roundtrip_and_envelope():
    box = SecretBox([_key()])
    token = box.encrypt(PLAINTEXT)
    assert token.startswith(ENVELOPE_VERSION + ":")
    assert PLAINTEXT not in token
    assert box.decrypt(token) == PLAINTEXT


def test_rotation_old_ciphertext_still_decrypts():
    """新钥在前、旧钥在后：旧密文仍可解，新密文用新钥。"""
    old_key, new_key = _key(), _key()
    old_box = SecretBox([old_key])
    token_old = old_box.encrypt(PLAINTEXT)

    rotated = SecretBox([new_key, old_key])
    assert rotated.decrypt(token_old) == PLAINTEXT

    # reencrypt 滚到新钥之后，旧钥可以退役
    token_new = rotated.reencrypt(token_old)
    only_new = SecretBox([new_key])
    assert only_new.decrypt(token_new) == PLAINTEXT
    # 而没滚过的旧密文，退役后必须响，不能静默
    with pytest.raises(SecretBoxError, match="cannot be decrypted"):
        only_new.decrypt(token_old)


def test_mask_never_leaks_the_middle():
    masked = SecretBox.mask(PLAINTEXT)
    assert masked == "sk_live_••••4242"
    assert PLAINTEXT[8:-4] not in masked


def test_mask_hides_short_secrets_entirely():
    assert SecretBox.mask("tiny_key") == "••••"


def test_unknown_envelope_is_refused():
    box = SecretBox([_key()])
    with pytest.raises(SecretBoxError, match="envelope"):
        box.decrypt("v9:whatever")


def test_bad_key_material_fails_loud():
    with pytest.raises(SecretBoxError, match="invalid encryption key"):
        SecretBox(["not-a-fernet-key"])
    with pytest.raises(SecretBoxError):
        SecretBox([])
    with pytest.raises(SecretBoxError):
        SecretBox(["  ", ""])      # 全空白 = 没有可用密钥


def test_unconfigured_settings_disable_but_never_downgrade(monkeypatch):
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "SECRET_ENCRYPTION_KEYS", "", raising=False)
    assert get_secret_box() is None
    # 写路径必须拒绝，错误信息明说「不降级存明文」这条立场
    with pytest.raises(SecretBoxError, match="refusing to store"):
        require_secret_box()


def test_configured_settings_yield_working_box(monkeypatch):
    from thor_platform.config import settings

    k1, k2 = _key(), _key()
    monkeypatch.setattr(settings, "SECRET_ENCRYPTION_KEYS", f"{k1},{k2}",
                        raising=False)
    box = require_secret_box()
    assert box.decrypt(box.encrypt(PLAINTEXT)) == PLAINTEXT

    # 坏配置 ≠ 没配置：必须抛错而不是静默返回 None 关掉录入闸门
    monkeypatch.setattr(settings, "SECRET_ENCRYPTION_KEYS", "garbage",
                        raising=False)
    with pytest.raises(SecretBoxError):
        get_secret_box()
