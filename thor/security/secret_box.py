"""对称加密的密钥保管（批次 B · B6-3，batchB-plan §8.2）。

支付通道密钥要在管理端 UI 录入、免部署生效——这与「密钥不落业务表」的
纪律冲突，是有意识的让渡，因此让渡的部分必须补回来：**密文入库、明文
永不出库**。本模块是那道保管箱。

先认清它换来了什么：N 个通道密钥散在 env → 1 个主密钥在 env；加通道不用
改代码、主密钥可独立轮换、通道密钥不再出现在部署清单/CI/容器 env 里。
**没换来**：拿到主密钥 + 数据库 = 拿到全部通道密钥，主密钥的保管等级
必须高于任何单个通道密钥。

三条硬规则（B6-4/B6-7 的调用方约定，测试钉死）：

1. **主密钥未配置 = 拒绝存储**，不是降级存明文——``require_secret_box()``
   直接抛错，管理端据此禁用录入。
2. **明文永不出库**：读接口只回 ``mask()`` 的掩码与信封版本号，全库不存在
   能读回明文的 API。
3. **轮换用 MultiFernet**：``SECRET_ENCRYPTION_KEYS`` 逗号分隔、新钥在前——
   新钥加密、旧钥仍可解密；``reencrypt()`` 把旧密文滚到新钥上。
"""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

# 密文信封版本。改信封格式（不是换主密钥）才升它——解不开 v2 的老代码
# 至少能从前缀看出「这不是我认识的格式」，而不是拿去硬解。
ENVELOPE_VERSION = "v1"
_PREFIX = ENVELOPE_VERSION + ":"


class SecretBoxError(RuntimeError):
    """加密保管不可用或密文不可解。永远不要 except 掉之后继续存明文。"""


class SecretBox:
    """``keys[0]`` 加密，全部 keys 解密（轮换期新旧并存）。"""

    def __init__(self, keys: list[str]):
        if not keys:
            raise SecretBoxError("SecretBox needs at least one key")
        try:
            self._fernets = [Fernet(k.strip().encode()) for k in keys
                             if k.strip()]
        except (ValueError, TypeError) as e:
            raise SecretBoxError(
                f"invalid encryption key in SECRET_ENCRYPTION_KEYS: {e}"
            ) from e
        if not self._fernets:
            raise SecretBoxError("SecretBox needs at least one key")
        self._multi = MultiFernet(self._fernets)

    # ------------------------------------------------------------ 核心

    def encrypt(self, plaintext: str) -> str:
        return _PREFIX + self._multi.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext.startswith(_PREFIX):
            raise SecretBoxError(
                f"unknown ciphertext envelope (expected {_PREFIX!r})")
        try:
            return self._multi.decrypt(
                ciphertext[len(_PREFIX):].encode()).decode()
        except InvalidToken as e:
            raise SecretBoxError(
                "ciphertext cannot be decrypted with any configured key "
                "(wrong master key, or rotated out without reencrypt)") from e

    def reencrypt(self, ciphertext: str) -> str:
        """旧钥密文 → 新钥密文（B6-7 轮换脚本用）。旧钥只解密不加密，
        滚完之后才可以从 env 里摘掉。"""
        return self.encrypt(self.decrypt(ciphertext))

    # ------------------------------------------------------------ 掩码

    @staticmethod
    def mask(plaintext: str) -> str:
        """``sk_live_abc...4242`` → ``sk_live_••••4242``。

        短密钥全遮：前缀+尾码的信息量对短密钥来说太大，宁可什么都不给。
        """
        if len(plaintext) < 12:
            return "••••"
        return plaintext[:8] + "••••" + plaintext[-4:]


# ---------------------------------------------------------------- 工厂

def get_secret_box() -> SecretBox | None:
    """未配置主密钥返回 None（调用方据此禁用录入）；配置了但格式坏直接抛
    ``SecretBoxError``——坏配置不是「没配置」，静默当没配置会把录入闸门
    错误地关上而没人知道为什么。"""
    from thor_platform.config import settings

    raw = (getattr(settings, "SECRET_ENCRYPTION_KEYS", "") or "").strip()
    if not raw:
        return None
    return SecretBox(raw.split(","))


def require_secret_box() -> SecretBox:
    """写路径入口：主密钥未配置 = 拒绝存储，不是降级存明文。"""
    box = get_secret_box()
    if box is None:
        raise SecretBoxError(
            "SECRET_ENCRYPTION_KEYS is not configured; refusing to store "
            "channel secrets (plaintext fallback is not a fallback, "
            "it is a leak)")
    return box
