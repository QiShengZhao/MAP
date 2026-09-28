"""Check the CI native binary contract without starting any service."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("override", [None, "/private/tmp/explicit-six-block-pg/bin"])
def test_native_fixture_uses_the_explicit_ci_postgresql_binary_directory(override):
    environment = dict(os.environ)
    environment.pop("SIX_BLOCK_PG_BIN", None)
    if override:
        environment["SIX_BLOCK_PG_BIN"] = override
    result = subprocess.run(
        [sys.executable, "-c", "from integration.six_blocks.live_fixture import PG_BIN; print(PG_BIN)"],
        cwd=Path(__file__).resolve().parents[1], env=environment,
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr[-1000:]
    assert result.stdout.strip() == (override or "/opt/homebrew/opt/postgresql@15/bin")
