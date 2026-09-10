import asyncio,json,time
import httpx
from sqlalchemy import select
from app.domain.models import User,Tenant,TenantMember
from app.infra import db as db_mod
from app.infra.db import set_service_context
from app.infra.redis_client import get_redis
from app.security.jwt_keys import _issue,revoke,verify
async def main():
 tokens=[];results=[]
 try:
  async with db_mod.session_factory() as db:
   await set_service_context(db)
   admin=(await db.execute(select(User,TenantMember).join(TenantMember,TenantMember.user_id==User.id).where(User.is_platform_admin.is_(True),User.disabled_at.is_(None)).limit(1))).first()
   erp=(await db.execute(select(User,TenantMember).join(TenantMember,TenantMember.user_id==User.id).join(Tenant,Tenant.id==TenantMember.tenant_id).where(User.is_platform_admin.is_(False),User.disabled_at.is_(None),Tenant.commerce_kind=='self_operated',TenantMember.role.in_(['owner','admin'])).limit(1))).first()
   assert admin and erp
  async with httpx.AsyncClient(timeout=60) as client:
   for kind,pair in [('admin',admin),('erp',erp)]:
    u,m=pair;token=_issue(u.id,m.tenant_id,m.role,'access',300,platform_admin=u.is_platform_admin);tokens.append(token)
    paths=['/v1/platform/overview?by_tenant=1','/v1/platform/payouts?status=requested&page_size=200','/v1/platform/shops?status=apply&page_size=1','/v1/platform/payment-channels'] if kind=='admin' else ['/v1/erp/stats/overview','/v1/erp/stats/trend?days=7','/v1/erp/commerce/overview','/v1/erp/ops/health','/v1/erp/channels/connections']
    for path in paths:
     start=time.monotonic();r=await client.get('https://'+kind+'.metaflowing.com'+path,headers={'Authorization':'Bearer '+token});elapsed=round(time.monotonic()-start,2)
     entry={'app':kind,'path':path,'status':r.status_code,'seconds':elapsed};results.append(entry)
     if r.status_code==200:
      body=r.json();entry['keys']=list(body)
      if path.startswith('/v1/platform/overview'):entry['shop_keys']=list(body.get('shop',{}));entry['shop_count']=len(body.get('shop',{}).get('by_tenant',[]))
     print(json.dumps(entry),flush=True)
    denied='/v1/erp/stats/overview' if kind=='admin' else '/v1/platform/overview'
    r=await client.get('https://'+kind+'.metaflowing.com'+denied,headers={'Authorization':'Bearer '+token});assert r.status_code==403,(kind,'boundary',r.status_code)
   assert all(r['status']==200 for r in results), 'Preflight API failure'
 finally:
  for token in tokens:
   claims=verify(token)
   if claims:await revoke(claims['jti'],claims['exp'])
  await (await get_redis()).aclose()
  await db_mod.engine.dispose()
asyncio.run(main())
