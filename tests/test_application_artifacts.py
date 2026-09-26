import importlib.util
import json
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_application_artifacts.py"


def write(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def scan_repository(root):
    assert SCRIPT.is_file(), "artifact boundary scanner must exist"
    spec = importlib.util.spec_from_file_location("artifact_scanner", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.scan_repository(root)


def test_docker_copy_sources_are_owner_scoped(tmp_path):
    write(tmp_path, "thor/Dockerfile", "COPY MAPstore MAPstore\nCOPY thor thor\n")
    write(tmp_path, "thor/Dockerfile.platform", "COPY . .\n")
    write(
        tmp_path, "MAPstore/services/Dockerfile",
        "COPY thor_platform/db.py /srv/core/db.py\nCOPY MAPstore MAPstore\n",
    )
    assert [(v["file"], v["line"], v["rule"]) for v in scan_repository(tmp_path)] == [
        ("MAPstore/services/Dockerfile", 1, "docker-cross-source"),
        ("thor/Dockerfile", 1, "docker-cross-source"),
        ("thor/Dockerfile.platform", 1, "docker-broad-source"),
    ]


def test_json_docker_copy_sources_are_scanned(tmp_path):
    write(
        tmp_path, "thor/Dockerfile",
        'COPY ["MAPstore", "/srv/MAPstore"]\n'
        'COPY --chown=1000:1000 ["thor_platform/db.py", "/srv/db.py"]\n',
    )
    assert [(v["line"], v["source"]) for v in scan_repository(tmp_path)] == [
        (1, "MAPstore"),
        (2, "thor_platform/db.py"),
    ]


def test_strict_gate_rejects_cross_copy(tmp_path):
    write(tmp_path, "thor/Dockerfile", "COPY MAPstore MAPstore\n")
    assert SCRIPT.is_file(), "artifact boundary scanner must exist"
    run = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(tmp_path), "--strict"],
        capture_output=True, text=True,
    )
    assert run.returncode == 1
    assert json.loads(run.stdout)["violation_count"] == 1


def test_app_specific_deployments_reject_cross_upstreams(tmp_path):
    write(tmp_path, "docker-compose.shop.yml", "dockerfile: thor/Dockerfile.platform\n")
    write(tmp_path, "docker-compose.thor.yml", "- ./MAPstore/static:/srv/static:ro\n")
    write(
        tmp_path, "MAPstore/deploy/k8s-shop.yaml",
        "proxy_pass http://api.thor.svc.cluster.local:80;\n",
    )
    assert [(v["file"], v["rule"]) for v in scan_repository(tmp_path)] == [
        ("MAPstore/deploy/k8s-shop.yaml", "deployment-cross-reference"),
        ("docker-compose.shop.yml", "deployment-cross-reference"),
        ("docker-compose.thor.yml", "deployment-cross-reference"),
    ]
