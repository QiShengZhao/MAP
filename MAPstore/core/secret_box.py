"""Commerce-owned envelope encryption for credentials stored by Shop services."""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

ENVELOPE_VERSION = "v1"
_PREFIX = ENVELOPE_VERSION + ":"


class SecretBoxError(RuntimeError):
    """Encryption is unavailable or the stored ciphertext cannot be opened."""


class SecretBox:
    """Encrypt with the first key and decrypt with any configured key."""

    def __init__(self, keys: list[str]):
        if not keys:
            raise SecretBoxError("SecretBox needs at least one key")
        try:
            self._fernets = [Fernet(key.strip().encode()) for key in keys
                             if key.strip()]
        except (ValueError, TypeError) as exc:
            raise SecretBoxError(
                f"invalid encryption key in COMMERCE_SECRET_ENCRYPTION_KEYS: {exc}"
            ) from exc
        if not self._fernets:
            raise SecretBoxError("SecretBox needs at least one key")
        self._multi = MultiFernet(self._fernets)

    def encrypt(self, plaintext: str) -> str:
        return _PREFIX + self._multi.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext.startswith(_PREFIX):
            raise SecretBoxError(f"unknown ciphertext envelope (expected {_PREFIX!r})")
        try:
            return self._multi.decrypt(ciphertext[len(_PREFIX):].encode()).decode()
        except InvalidToken as exc:
            raise SecretBoxError(
                "ciphertext cannot be decrypted with any configured key "
                "(wrong Commerce keyring, or rotated out without reencrypt)") from exc

    def reencrypt(self, ciphertext: str) -> str:
        return self.encrypt(self.decrypt(ciphertext))

    @staticmethod
    def mask(plaintext: str) -> str:
        if len(plaintext) < 12:
            return "••••"
        return plaintext[:8] + "••••" + plaintext[-4:]


def get_secret_box() -> SecretBox | None:
    from MAPstore.core.config import settings

    raw = (settings.COMMERCE_SECRET_ENCRYPTION_KEYS or "").strip()
    return SecretBox(raw.split(",")) if raw else None


def require_secret_box() -> SecretBox:
    box = get_secret_box()
    if box is None:
        raise SecretBoxError(
            "COMMERCE_SECRET_ENCRYPTION_KEYS is not configured; refusing to "
            "store Commerce credentials in plaintext")
    return box
