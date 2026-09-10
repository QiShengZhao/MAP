"""Explicitly authorized account handover; no passwords or mail are generated."""
import asyncio,json,os,sys,uuid
from pathlib import Path
from sqlalchemy import select,text
from app.config import settings
from app.domain.models import User,Tenant,TenantMember,PLATFORM_TENANT_SLUG
from app.infra import db as db_mod
from app.infra.db import set_service_context
from app.infra.redis_client import get_redis
from app.security.access_denial import deny_platform_admin,allow_platform_admin
ROOT=Path('/release');SELF='3422878391@qq.com';MANAGER='zhaoqisheng2021@outlook.com'
async def main(mode):
 assert mode in ('prepare','activate','rollback')
 async with db_mod.session_factory() as db:
  await set_service_context(db)
  await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('erp-accounts-20260909'))"))
  owner=await db.scalar(select(User).where(User.email==SELF).with_for_update())
  assert owner and not owner.disabled_at
  tenant=await db.scalar(select(Tenant).where(Tenant.slug==PLATFORM_TENANT_SLUG))
  assert tenant and tenant.id=='d31eed6a-c37f-4566-b3ee-2e69509546cf'
  membership=await db.scalar(select(TenantMember).where(TenantMember.user_id==owner.id,TenantMember.tenant_id==tenant.id))
  assert membership and membership.role=='owner'
  manager=await db.scalar(select(User).where(User.email==MANAGER).with_for_update())
  if mode=='prepare':
   assert settings.SMTP_HOST and (settings.SMTP_FROM or settings.SMTP_USER),'email-code login not configured'
   backup=ROOT/'account-before.json'
   if not backup.exists():
    backup.write_text(json.dumps({'self_user_id':owner.id,'self_was_manager':owner.is_platform_admin,'manager_existed':bool(manager),'manager_user_id':manager.id if manager else str(uuid.uuid4()),'manager_was_manager':manager.is_platform_admin if manager else False},indent=2)+'\n');backup.chmod(0o600)
   prior=json.loads(backup.read_text());assert prior['self_user_id']==owner.id
   if manager is None:
    manager=User(id=prior['manager_user_id'],email=MANAGER,password_hash=None,display_name='平台管理',is_platform_admin=True)
    db.add(manager);await db.flush()
   assert manager.id==prior['manager_user_id'] and not manager.disabled_at
   manager.is_platform_admin=True
   memberships=(await db.scalars(select(TenantMember).where(TenantMember.user_id==manager.id))).all()
   assert all(m.tenant_id!=tenant.id for m in memberships),'management account must not join self store'
   if not memberships:
    managed=Tenant(name='平台管理',slug='platform-management-'+uuid.uuid4().hex[:12],plan='free')
    db.add(managed);await db.flush()
    db.add(TenantMember(user_id=manager.id,tenant_id=managed.id,role='owner'))
   await db.commit()
   await allow_platform_admin(await get_redis(),manager.id)
   print(json.dumps({'phase':'prepared','management_email':MANAGER,'login':'email_code','self_admin_retained':bool(owner.is_platform_admin)}))
  elif mode=='activate':
   assert (ROOT/'manager-ready.json').exists(),'new manager must pass live authorization before handover'
   assert manager and manager.is_platform_admin and not manager.disabled_at
   assert await db.scalar(select(TenantMember).where(TenantMember.user_id==manager.id))
   owner.is_platform_admin=False
   await db.commit()
   await deny_platform_admin(await get_redis(),owner.id)
   print(json.dumps({'phase':'activated','self_email':SELF,'management_email':MANAGER}))
  else:
   prior=json.loads((ROOT/'account-before.json').read_text())
   assert prior['self_user_id']==owner.id
   owner.is_platform_admin=prior['self_was_manager']
   await db.commit()
   if owner.is_platform_admin:await allow_platform_admin(await get_redis(),owner.id)
   print(json.dumps({'phase':'rolled_back','self_management_restored':owner.is_platform_admin,'new_management_account_preserved':bool(manager and manager.is_platform_admin)}))
asyncio.run(main(sys.argv[1]))
