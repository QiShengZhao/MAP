"""Portable owner-test PG binaries without importing a shared app kernel."""
import ast
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = (
    "MAPstore.tests.adoption_pg_fixture",
    "thor.tests.adoption_pg_fixture",
    "thor.tests.test_thor_commerce_authority_migration",
    "MAPstore.tests.test_commerce_identity_migration",
)


@pytest.mark.parametrize("module", FIXTURES)
@pytest.mark.parametrize("configured", [False, True])
def test_owner_test_binary_contract_is_explicit_and_default_remains_local(module, configured):
    env = {key: value for key, value in os.environ.items() if key in {"PATH", "LANG", "SYSTEMROOT"}}
    selected = "/private/tmp/explicit-owner-test-pg16/bin"
    if configured:
        env["APP_TEST_PG_BIN"] = selected
    script = ("import sys, importlib; sys.path.insert(0, sys.argv[1]); "
              "print(importlib.import_module(sys.argv[2]).PG_BIN)")
    result = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(ROOT), module],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr[-3000:]
    assert result.stdout.strip() == (selected if configured else "/opt/homebrew/opt/postgresql@15/bin")


def test_required_commerce_identity_native_pg_gate_cannot_skip_missing_binary():
    source = ROOT / "MAPstore/tests/test_commerce_identity_migration.py"
    function = next(node for node in ast.parse(source.read_text()).body
                    if isinstance(node, ast.AsyncFunctionDef)
                    and node.name == "test_isolated_postgresql_copy_verify_and_atomic_admin_audit")
    assert not any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and isinstance(node.func.value, ast.Name)
                   and node.func.value.id == "pytest" and node.func.attr == "skip"
                   for node in ast.walk(function)), "identity native copy is a required release gate"
    assert any(isinstance(node, ast.Assert) for node in ast.walk(function))
