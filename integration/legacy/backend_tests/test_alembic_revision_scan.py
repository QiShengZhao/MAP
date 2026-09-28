"""Release gate must inspect real assignments and fail closed on malformed files."""
import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
LEGACY_VERSIONS = ROOT / 'integration/legacy/thor_alembic_versions'
T17_SCRIPT = ROOT / 'integration/legacy/t17_migration_release_gate.py'
t17_spec = importlib.util.spec_from_file_location('t17_release_gate', T17_SCRIPT)
t17_gate = importlib.util.module_from_spec(t17_spec)
t17_spec.loader.exec_module(t17_gate)

SCRIPT = Path(__file__).resolve().parents[3] / 'thor/scripts/check_alembic_revisions.py'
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


def test_marketplace_migrations_are_archived_outside_thor_release_chain():
    revs, downs = gate._scan(str(LEGACY_VERSIONS))
    assert '0188' in revs and '0189' in revs
    assert downs['0188'] == ['0187']
    assert downs['0189'] == ['0188']
    assert revs['0203'] == ['20260911_0203_marketplace_identity_link_governance.py']
    assert revs['0203b'] == ['20260911_0203b_order_content_attribution.py']
    assert revs['0204s'] == ['20260911_0204s_shop_saved_searches.py']
    assert revs['0205'] == ['20260911_0205_storefront_schedule_operation_key.py']
    assert downs['0204s'] == ['0203', '0203b']
    assert downs['0204'] == ['0203', '0203b', '0204s']
    assert downs['0205'] == ['0204']
    assert revs['0206'] == ['20260911_0206_after_sales_decision_facts.py']
    assert downs['0206'] == ['0205']
    assert revs['0207'] == ['20260912_0207_shop_quote_snapshot.py']
    assert downs['0207'] == ['0206']
    assert revs['0208'] == ['20260912_0208_t15_signal_outbox.py']
    assert downs['0208'] == ['0207']
    assert revs['0209'] == ['20260912_0209_t15_signal_digest.py']
    assert downs['0209'] == ['0208']
    assert revs['0210'] == ['20260912_0210_marketplace_offer_identity_fields.py']
    assert downs['0210'] == ['0209']
    assert revs['0211'] == ['20260921_0211_execution_invocations.py']
    assert downs['0211'] == ['0210']
    assert revs['0212'] == ['20260921_0212_execution_dispatch_outbox.py']
    assert downs['0212'] == ['0211']
    assert revs['0213'] == ['20260921_0213_execution_waits.py']
    assert downs['0213'] == ['0212']
    assert revs['0214'] == ['20260922_0214_agent_delegation_runtime.py']
    assert downs['0214'] == ['0213']
    assert revs['0215'] == ['20260927_0215_version_operation_outbox.py']
    assert downs['0215'] == ['0214']
    assert gate._heads(downs) == ['0215']
    assert len(revs) == 207
    active, parents = gate._scan(str(ROOT / 'thor/alembic/versions'))
    assert active == {'thor_0001': ['20260927_thor_0001_baseline.py']}
    assert parents == {'thor_0001': []}


def test_t17_release_graph_is_dynamic_but_enforces_0215_parent_0214():
    class Revision:
        down_revision = '0214'

    class Graph:
        def get_heads(self):
            return ['0215']

        def get_revision(self, revision):
            assert revision == '0215'
            return Revision()

        def walk_revisions(self):
            return iter(range(207))

    assert t17_gate._release_graph(Graph()) == {
        'heads': ['0215'], 'head': '0215', 'parent': '0214',
        'revision_count': 207, 'expected_head': '0215', 'expected_parent': '0214',
    }


def test_t17_uses_thor_migration_tree_after_repository_split():
    assert t17_gate.THOR == ROOT / 'thor'
    assert t17_gate.VERSIONS == LEGACY_VERSIONS


def test_t17_tail_release_checks_use_fixed_version_pairs_not_head_parent():
    assert t17_gate.RELEASE_ROUND_TRIP_PAIRS == (
        ('0206', '0207', 'quote_snapshot'),
        ('0207', '0208', 't15_signal_outbox'),
        ('0208', '0209', 't15_event_digest'),
        ('0209', '0210', 'marketplace_offer_identity'),
        ('0210', '0211', 'execution_invocations'),
        ('0211', '0212', 'execution_dispatch_outbox'),
        ('0212', '0213', 'execution_waits'),
        ('0213', '0214', 'agent_delegation_runtime'),
        ('0214', '0215', 'version_operation_outbox'),
    )
    source = T17_SCRIPT.read_text(encoding='utf-8')
    assert 'EXPECTED_PARENT' not in source
    assert 'head_downgrade_fail_closed' in source
    assert '0210 ownership is ambiguous' in source
    migration_source = (
        LEGACY_VERSIONS / '20260921_0211_execution_invocations.py'
    ).read_text(encoding='utf-8')
    assert '0211 ownership is ambiguous' in migration_source
    dispatch_migration_source = (
        LEGACY_VERSIONS / '20260921_0212_execution_dispatch_outbox.py'
    ).read_text(encoding='utf-8')
    assert '0212 ownership marker is ambiguous' in dispatch_migration_source
    wait_migration_source = (
        LEGACY_VERSIONS / '20260921_0213_execution_waits.py'
    ).read_text(encoding='utf-8')
    assert '0213 ownership marker is ambiguous' in wait_migration_source
    delegation_migration_source = (
        LEGACY_VERSIONS / '20260922_0214_agent_delegation_runtime.py'
    ).read_text(encoding='utf-8')
    assert '0214 ownership marker is ambiguous' in delegation_migration_source
    assert 'pg_catalog.pg_attribute' in delegation_migration_source
    assert 'pg_catalog.pg_type' in delegation_migration_source
    assert '_qualified_pg_name' in delegation_migration_source
    assert "waiting_children" in delegation_migration_source
    for before, after, _ in t17_gate.RELEASE_ROUND_TRIP_PAIRS:
        assert f'"{before}"' in source
        assert f'"{after}"' in source


def test_t17_normalizes_current_bootstrap_to_real_0212_predecessors():
    source = T17_SCRIPT.read_text(encoding='utf-8')
    assert '_remove_0212_bootstrap_surface(admin, dispatch_schema)' in source
    assert '_normalize_0212_wait_predecessor(admin, wait_schema)' in source
    assert 'DROP TABLE IF EXISTS {qschema}.execution_dispatch_outbox' in source
    assert 'DROP TABLE IF EXISTS {qschema}.execution_waits' in source
    assert 'ADD CONSTRAINT uq_execution_dispatch_outbox_execution' in source
    assert 'DROP COLUMN IF EXISTS dispatch_generation' in source
    assert '**_assert_head(dispatch_engine, "0212")' in source
    assert '_normalize_0214_run_predecessor(admin, delegation_schema)' in source
    assert 't17_0213_to_0214' in source
    assert '0214_to_0213_downgrade_fail_closed' in source


@pytest.mark.parametrize('check_name', [
    '0214_same_named_schema_isolation',
    '0214_wrong_status_enum_fail_closed',
    '0214_malformed_scalar_default_fail_closed',
    '0214_downgrade_rows_preserved',
])
def test_t17_covers_0214_postgres_identity_and_data(check_name):
    assert check_name in T17_SCRIPT.read_text(encoding='utf-8')


def test_initial_postgres_bootstrap_removes_non_ascii_sql_comments():
    migration_path = LEGACY_VERSIONS / '20250611_0001_initial_schema.py'
    migration_spec = importlib.util.spec_from_file_location('initial_schema', migration_path)
    migration = importlib.util.module_from_spec(migration_spec)
    migration_spec.loader.exec_module(migration)
    sql = 'SELECT 1;\n-- 中文说明不应发送给 psycopg2\nSELECT 2;'
    assert migration._ascii_sql(sql) == 'SELECT 1;\nSELECT 2;'
    assert migration._ascii_sql(migration.RLS_SQL).isascii()
