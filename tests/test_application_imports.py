import importlib.util
import json
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_application_imports.py"


def test_cross_application_imports_fail_strict_gate(tmp_path):
    for name, source in {
        "thor/entry.py": "from MAPstore.backend import domain\n",
        "thor/own.py": "import thor.api\n",
        "MAPstore/service.py": "import thor.execution\n",
        "MAPstore/core.py": "import thor_platform.db\n",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    assert SCRIPT.is_file(), "boundary scanner must exist"
    spec = importlib.util.spec_from_file_location("boundary_scanner", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    records = module.scan_repository(tmp_path)
    assert [(r["file"], r["target"]) for r in records] == [
        ("MAPstore/core.py", "thor_platform.db"),
        ("MAPstore/service.py", "thor.execution"),
        ("thor/entry.py", "MAPstore.backend"),
    ]
    run = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(tmp_path), "--strict"],
        capture_output=True, text=True,
    )
    assert run.returncode == 1
    assert json.loads(run.stdout)["violation_count"] == 3


def test_literal_dynamic_imports_are_not_invisible(tmp_path):
    source = tmp_path / "thor/dynamic.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        "import importlib\n"
        "importlib.import_module('MAPstore.services.shop_order')\n"
        "__import__('MAPstore.backend.domain')\n"
        "from . import local_module\n",
    )
    spec = importlib.util.spec_from_file_location("boundary_scanner", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    records = module.scan_repository(tmp_path)
    assert [(r["line"], r["target"]) for r in records] == [
        (2, "MAPstore.services.shop_order"),
        (3, "MAPstore.backend.domain"),
    ]


def test_import_module_alias_is_scanned(tmp_path):
    source = tmp_path / "thor/dynamic.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        "from importlib import import_module\n"
        "import_module('MAPstore.backend')\n"
        "from importlib import import_module as load\n"
        "load('thor_platform.db')\n"
    )
    spec = importlib.util.spec_from_file_location("boundary_scanner", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    records = module.scan_repository(tmp_path)
    assert [(r["line"], r["target"]) for r in records] == [
        (2, "MAPstore.backend"),
        (4, "thor_platform.db"),
    ]
