from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_thor_platform_image_does_not_shadow_python_stdlib():
    dockerfile = (ROOT / "thor/Dockerfile.platform").read_text()
    assert "ENV PYTHONPATH=/srv" in dockerfile.splitlines()
    assert "ENV PYTHONPATH=/srv/thor:/srv" not in dockerfile
