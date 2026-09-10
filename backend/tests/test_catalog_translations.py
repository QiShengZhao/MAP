"""Text maintenance preserves commerce identity and rejects stale/foreign input."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from MAPstore.scripts.apply_catalog_translations import plan_product, write_backup


def fixture_product():
    p = SimpleNamespace(id='p', tenant_id='t', slug='item', name='English', description='Text',
                        names={'fr': 'Reviewed'}, descriptions={}, price_cents=123, stock=7)
    row = {'id': 'p', 'slug': 'item',
           'source_sha256': hashlib.sha256(b'English\0Text').hexdigest(),
           'names': {'en': 'English', 'fr': 'New'}, 'descriptions': {'en': 'Text', 'fr': 'Texte'}}
    return p, row


def test_plan_preserves_existing_copy_and_never_mutates_commerce():
    p, row = fixture_product()
    before = dict(vars(p))
    plan = plan_product(p, row, 't', ['en', 'fr'])
    assert plan['after']['names'] == {'en': 'English', 'fr': 'Reviewed'}
    assert plan['after']['descriptions']['fr'] == 'Texte'
    assert vars(p) == before
    assert set(plan['after']) == {'names', 'descriptions'}


@pytest.mark.parametrize('change', ['foreign', 'stale', 'missing'])
def test_plan_fails_closed(change):
    p, row = fixture_product()
    if change == 'foreign': p.tenant_id = 'other'
    if change == 'stale': p.description = 'Changed'
    if change == 'missing': row['names'].pop('fr')
    with pytest.raises(ValueError):
        plan_product(p, row, 't', ['en', 'fr'])


def test_backup_private_and_cannot_be_overwritten(tmp_path):
    dest = tmp_path / 'backup.json'
    write_backup(dest, {'value': '中文'})
    assert dest.stat().st_mode & 0o777 == 0o600
    assert json.loads(dest.read_text()) == {'value': '中文'}
    with pytest.raises(FileExistsError): write_backup(dest, {})


def test_release_manifest_covers_all_current_products_and_languages():
    root = Path(__file__).resolve().parents[2]
    data = json.loads((root / 'MAPstore/ops/catalog-translations-20260908.json').read_text())
    assert len(data['products']) == 16 and len(data['locales']) == 22
    for row in data['products']:
        assert row['source_sha256'] == hashlib.sha256((row['name'] + '\0' + row['description']).encode()).hexdigest()
        for field in ['names', 'descriptions']:
            assert set(row[field]) == set(data['locales'])
            assert all(v.strip() and '\ufffd' not in v for v in row[field].values())
