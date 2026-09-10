"""Compare global read DTOs to authoritative Platform DB across real admin scopes."""
import asyncio,json
import httpx
from sqlalchemy import select,func
from app.domain.models import User,Tenant,TenantMember,SellerShop
from app.infra import db as db_mod
from app.infra.db import set_service_context
from app.infra.redis_client import get_redis
from app.security.jwt_keys import _issue,verify,revoke
async def main():
 tokens=[];results=[]
 try:
  async with db_mod.session_factory() as db:
   await set_service_context(db)
   expected=set((await db.scalars(select(SellerShop.tenant_id).join(Tenant,Tenant.id==SellerShop.tenant_id))).all())
   pending=await db.scalar(select(func.count()).select_from(SellerShop).where(SellerShop.status=='apply'))
   admins=(await db.execute(select(User,TenantMember).join(TenantMember,TenantMember.user_id==User.id).where(User.is_platform_admin.is_(True),User.disabled_at.is_(None)).order_by(User.id,TenantMember.tenant_id).limit(4))).all()
   member=(await db.execute(select(User,TenantMember).join(TenantMember,TenantMember.user_id==User.id).where(User.is_platform_admin.is_(False),User.disabled_at.is_(None)).limit(1))).first()
   assert admins and member
  async with httpx.AsyncClient(timeout=40,headers={'Cache-Control':'no-cache'}) as client:
   for i,(user,membership) in enumerate(admins):
    token=_issue(user.id,membership.tenant_id,membership.role,'access',300,platform_admin=True);tokens.append(token)
    headers={'Authorization':'Bearer '+token}
    r=await client.get('https://admin.metaflowing.com/v1/platform/overview?by_tenant=1',headers=headers);assert r.status_code==200
    ids={row['tenant_id'] for row in r.json()['shop']['by_tenant']}
    assert ids==expected,('overview wrong global scope',i,len(ids),len(expected))
    r=await client.get('https://admin.metaflowing.com/v1/platform/shops?page_size=200',headers=headers);assert r.status_code==200
    body=r.json();assert body['total']==len(expected),(i,'shop total differs',body['total'],len(expected))
    if len(expected)<=200:assert {row['tenant_id'] for row in body['shops']}==expected
    r=await client.get('https://admin.metaflowing.com/v1/platform/shops?status=apply&page_size=1',headers=headers);assert r.status_code==200;assert r.json()['total']==pending
    results.append({'admin_scope':i,'global_shop_count':len(ids),'shop_total_verified':True,'pending_total_verified':True})
   user,membership=member;token=_issue(user.id,membership.tenant_id,membership.role,'access',300,platform_admin=False);tokens.append(token)
   for path in ['/v1/platform/overview','/v1/platform/shops']:
    r=await client.get('https://admin.metaflowing.com'+path,headers={'Authorization':'Bearer '+token});assert r.status_code==403,(path,r.status_code)
    results.append({'non_admin_path':path,'status':403})
  print(json.dumps({'passed':True,'checks':results},indent=2))
 finally:
  for token in tokens:
   claims=verify(token)
   if claims:await revoke(claims['jti'],claims['exp'])
  await (await get_redis()).aclose()
  await db_mod.engine.dispose()
asyncio.run(main())
