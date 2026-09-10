"""Issue short-lived existing-account sessions for an explicitly authorized smoke test.

The caller captures stdout into a private file, never logs its contents, and
must revoke both initial tokens and tokens returned by ERP session exchange.
"""
import asyncio,json
from sqlalchemy import select
from app.domain.models import User,Tenant,TenantMember
from app.infra import db as db_mod
from app.infra.db import set_service_context
from app.security.jwt_keys import _issue
async def main():
 result={}
 async with db_mod.session_factory() as db:
  await set_service_context(db)
  admin=(await db.execute(select(User,TenantMember,Tenant).join(TenantMember,TenantMember.user_id==User.id).join(Tenant,Tenant.id==TenantMember.tenant_id).where(User.is_platform_admin.is_(True),User.disabled_at.is_(None)).limit(1))).first()
  erp=(await db.execute(select(User,TenantMember,Tenant).join(TenantMember,TenantMember.user_id==User.id).join(Tenant,Tenant.id==TenantMember.tenant_id).where(User.is_platform_admin.is_(False),User.disabled_at.is_(None),Tenant.commerce_kind=='self_operated',TenantMember.role.in_(['owner','admin'])).limit(1))).first()
  assert admin and erp
  for kind,(u,m,t) in [('admin',admin),('erp',erp)]:
   result[kind]={'accessToken':_issue(u.id,m.tenant_id,m.role,'access',300,platform_admin=u.is_platform_admin),'refreshToken':'','tenantId':t.id,'role':m.role,'isPlatformAdmin':u.is_platform_admin,'tenants':[{'id':t.id,'name':t.name,'role':m.role}]}
 print(json.dumps(result))
 await db_mod.engine.dispose()
asyncio.run(main())
