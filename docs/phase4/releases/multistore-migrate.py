"""Platform-owned additive migration, without advancing unrelated service revisions."""
import asyncio, importlib.util, json
from pathlib import Path
from sqlalchemy import text
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.infra import db as db_mod

async def main():
 async with db_mod.session_factory() as db:
  await db.execute(text("SELECT set_config('app.is_service','true',true)"))
  await db.execute(text('SET LOCAL lock_timeout = \'10s\''))
  before=(await db.execute(text('SELECT count(*) FROM tenant_members'))).scalar_one()
  columns=(await db.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='tenants' AND table_schema='public'"))).scalars().all()
  assert 'commerce_kind' not in columns,'migration already applied; inspect before retry'
  spec=importlib.util.spec_from_file_location('multistore_migration','/release/migration.py')
  module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
  def apply(connection):
   with Operations.context(MigrationContext.configure(connection)):module.upgrade()
  connection=await db.connection()
  await connection.run_sync(apply)
  assert (await db.execute(text('SELECT count(*) FROM tenant_members'))).scalar_one()==before
  counts=dict((await db.execute(text('SELECT commerce_kind,count(*) FROM tenants GROUP BY commerce_kind'))).all())
  assert counts.get('self_operated')==1,counts
  await db.commit()
  Path('/release/migration-result.json').write_text(json.dumps({'applied':'0192 Platform tenant commerce kind','memberships_unchanged':before,'counts':counts}))
 await db_mod.engine.dispose()
 print('Platform migration verified')
asyncio.run(main())
