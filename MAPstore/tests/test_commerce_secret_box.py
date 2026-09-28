from pathlib import Path

import pytest
from cryptography.fernet import Fernet


def test_commerce_secret_box_reads_only_commerce_keyring(monkeypatch):
    from MAPstore.core.config import settings
    from MAPstore.core.secret_box import get_secret_box

    monkeypatch.setattr(settings, "COMMERCE_SECRET_ENCRYPTION_KEYS", "")
    monkeypatch.setenv("SECRET_ENCRYPTION_KEYS", Fernet.generate_key().decode())

    assert "SECRET_ENCRYPTION_KEYS" not in settings.model_fields
    assert get_secret_box() is None


def test_commerce_secret_box_preserves_envelope_and_key_rotation():
    from MAPstore.core.secret_box import ENVELOPE_VERSION, SecretBox

    old_key = Fernet.generate_key().decode()
    new_key = Fernet.generate_key().decode()
    old_box = SecretBox([old_key])
    ciphertext = old_box.encrypt("commerce-provider-secret")
    rotated = SecretBox([new_key, old_key])

    assert ciphertext.startswith(f"{ENVELOPE_VERSION}:")
    assert rotated.decrypt(ciphertext) == "commerce-provider-secret"
    assert SecretBox([new_key]).decrypt(rotated.reencrypt(ciphertext)) == (
        "commerce-provider-secret")


def test_commerce_secret_box_fails_closed_when_unconfigured(monkeypatch):
    from MAPstore.core.config import settings
    from MAPstore.core.secret_box import SecretBoxError, require_secret_box

    monkeypatch.setattr(settings, "COMMERCE_SECRET_ENCRYPTION_KEYS", "")

    with pytest.raises(SecretBoxError, match="refusing to store"):
        require_secret_box()


def test_commerce_secret_box_rejects_ciphertext_without_matching_key():
    from MAPstore.core.secret_box import SecretBox, SecretBoxError

    writer = SecretBox([Fernet.generate_key().decode()])
    reader = SecretBox([Fernet.generate_key().decode()])

    with pytest.raises(SecretBoxError, match="cannot be decrypted"):
        reader.decrypt(writer.encrypt("credential"))


def test_shop_order_image_uses_commerce_secret_box_not_thor_source():
    root = Path(__file__).resolve().parents[2]
    dockerfile = (root / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "MAPstore/core/secret_box.py" in dockerfile
    assert "thor/security/secret_box.py" not in dockerfile
