"""The signed ERP-to-Order context is a Commerce-owned protocol."""

import importlib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_internal_context_signer_is_commerce_owned():
    module = importlib.import_module("MAPstore.runtime.internal_service_auth")
    assert Path(module.__file__).is_relative_to(ROOT / "MAPstore")
    assert not (ROOT / "thor/platform/infra/internal_service_auth.py").exists()


def test_commerce_image_does_not_copy_thor_signer():
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "COPY MAPstore/runtime /srv/backend/MAPstore/runtime" in dockerfile
    assert "thor/platform/infra/internal_service_auth.py" not in dockerfile
