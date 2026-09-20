"""Release gate must inspect real assignments and fail closed on malformed files."""
import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'thor/scripts/check_alembic_revisions.py'
spec = importlib.util.spec_from_file_location('revision_gate', SCRIPT)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def test_plain_annotated_and_merge_assignments_ignore_docstrings(tmp_path):
    (tmp_path / 'a.py').write_text('revision: str = "a"\ndown_revision = None\n')
    (tmp_path / 'b.py').write_text('"""A comment claiming revision=fake and down_revision=other."""\nrevision = "b"\ndown_revision: str = "a"\n')
    (tmp_path / 'c.py').write_text("revision='c'\ndown_revision=('a', 'b')\n")
    (tmp_path / '__init__.py').write_text('')
    revs, downs = gate._scan(str(tmp_path))
    assert set(revs) == {'a', 'b', 'c'}
    assert downs == {'a': [], 'b': ['a'], 'c': ['a', 'b']}
    assert gate._heads(downs) == ['c']


@pytest.mark.parametrize('source', ['revision="a"', 'revision=make_id()\ndown_revision=None', '"""revision="a"""'])
def test_unparseable_migration_blocks_release(tmp_path, source):
    (tmp_path / 'broken.py').write_text(source)
    result = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 1
    assert '[FAIL]' in result.stdout


def test_marketplace_migrations_are_in_release_chain():
    revs, downs = gate._scan(str(SCRIPT.parents[1] / 'alembic/versions'))
    assert '0188' in revs and '0189' in revs
    assert downs['0188'] == ['0187']
    assert downs['0189'] == ['0188']
