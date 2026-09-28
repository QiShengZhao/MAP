import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text


def migration():
    path=Path(__file__).resolve().parents[3]/'integration/legacy/thor_alembic_versions/20260908_0189_marketplace_offers.py'
    spec=importlib.util.spec_from_file_location('offers_migration',path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_offer_schema_sqlite_roundtrip():
    engine=create_engine('sqlite://')
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migration().upgrade()
            migration().upgrade()
            assert {'marketplace_products','marketplace_offers'} <= set(inspect(conn).get_table_names())
            assert 'uq_marketplace_offer_seller_sku' in {c['name'] for c in inspect(conn).get_unique_constraints('marketplace_offers')}
            migration().downgrade()
            assert not inspect(conn).has_table('marketplace_offers')
    engine.dispose()


def test_offer_schema_postgres_curator_isolation():
    url=os.environ.get('CATALOG_SEARCH_TEST_URL')
    if not url:pytest.skip('requires isolated PostgreSQL')
    engine=create_engine(url)
    suffix=uuid.uuid4().hex
    schema,role='offers_'+suffix,'reader_'+suffix
    try:
        with engine.connect() as conn:
            tx=conn.begin()
            try:
                conn.execute(text(f'CREATE SCHEMA {schema}'))
                conn.execute(text(f'SET LOCAL search_path TO {schema}, public'))
                with Operations.context(MigrationContext.configure(conn)):
                    migration().upgrade()
                    migration().upgrade()
                conn.execute(text(f'CREATE ROLE {role} NOSUPERUSER NOBYPASSRLS'))
                conn.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO {role}'))
                conn.execute(text(f'GRANT SELECT,INSERT ON marketplace_products,marketplace_offers TO {role}'))
                conn.execute(text("INSERT INTO marketplace_products VALUES ('master','curator','Item','Brand','Model','exact spec',true,'admin',now())"))
                conn.execute(text(f'SET LOCAL ROLE {role}'))
                conn.execute(text("SELECT set_config('app.tenant_id','merchant',true)"))
                assert conn.scalar(text('SELECT count(*) FROM marketplace_products'))==0
                conn.execute(text("SELECT set_config('app.public_seller_ids','[\"curator\"]',true)"))
                assert conn.scalar(text('SELECT count(*) FROM marketplace_products'))==0
                conn.execute(text("SELECT set_config('app.tenant_id','curator',true)"))
                assert conn.scalar(text('SELECT count(*) FROM marketplace_products'))==1
            finally:tx.rollback()
    finally:engine.dispose()


def test_offer_governance_schema_sqlite_roundtrip():
    path = Path(__file__).resolve().parents[3] / 'integration/legacy/thor_alembic_versions/20260910_0194_marketplace_offer_governance.py'
    spec = importlib.util.spec_from_file_location('offer_governance_migration', path)
    governance = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(governance)
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migration().upgrade()
            governance.upgrade()
            governance.upgrade()
            tables = set(inspect(conn).get_table_names())
            assert 'marketplace_offer_audits' in tables
            assert 'source_snapshot' in {c['name'] for c in inspect(conn).get_columns('marketplace_offers')}
            governance.downgrade()
            assert 'marketplace_offer_audits' not in set(inspect(conn).get_table_names())
    engine.dispose()


def test_offer_governance_audit_postgres_force_rls():
    url = os.environ.get('CATALOG_SEARCH_TEST_URL')
    if not url:
        pytest.skip('requires isolated PostgreSQL')
    path = Path(__file__).resolve().parents[3] / 'integration/legacy/thor_alembic_versions/20260910_0194_marketplace_offer_governance.py'
    spec = importlib.util.spec_from_file_location('offer_governance_rls', path)
    governance = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(governance)
    from MAPstore.backend.domain.catalog_models import MarketplaceOfferAudit
    engine = create_engine(url)
    suffix = uuid.uuid4().hex
    schema, role = 'offer_audit_' + suffix, 'reader_' + suffix
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                conn.execute(text(f'CREATE SCHEMA {schema}'))
                conn.execute(text(f'SET LOCAL search_path TO {schema}, public'))
                with Operations.context(MigrationContext.configure(conn)):
                    migration().upgrade()
                    governance.upgrade()
                conn.execute(MarketplaceOfferAudit.__table__.insert().values(
                    id='audit', tenant_id='curator', offer_id='offer', action='approved',
                    reason='', catalog_product_id='master', previous_catalog_product_id='',
                    seller_tenant_id='seller', product_id='product', variant_id='',
                    condition='new', identity_hash='0' * 64, source_snapshot={},
                    reviewed_by='admin'))
                conn.execute(text(f'CREATE ROLE {role} NOSUPERUSER NOBYPASSRLS'))
                conn.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO {role}'))
                conn.execute(text(f'GRANT SELECT ON marketplace_offer_audits TO {role}'))
                conn.execute(text(f'SET LOCAL ROLE {role}'))
                conn.execute(text("SELECT set_config('app.tenant_id', 'other', true)"))
                assert conn.scalar(text('SELECT count(*) FROM marketplace_offer_audits')) == 0
                conn.execute(text("SELECT set_config('app.tenant_id', 'curator', true)"))
                assert conn.scalar(text('SELECT count(*) FROM marketplace_offer_audits')) == 1
            finally:
                tx.rollback()
    finally:
        engine.dispose()
