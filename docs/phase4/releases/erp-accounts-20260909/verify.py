"""Read-only real-entry-point checks using actual assigned identities."""
import asyncio,hashlib,json,re
from pathlib import Path
import httpx
from sqlalchemy import select
from app.domain.models import User,Tenant,TenantMember,PLATFORM_TENANT_SLUG
from app.infra import db as db_mod
from app.infra.db import set_service_context
from app.infra.redis_client import get_redis
from app.security.jwt_keys import _issue,verify,revoke
from app.security.access_denial import is_platform_admin_denied
R=Path('/release')
def normalized(body):
 s=body.decode();s=re.sub(r'<script type="module" src="https://static\.cloudflareinsights\.com/beacon\.min\.js/[^"<>]+"[^>]*></script>','',s)
 return re.sub(r'>\s+<','><',s).strip()
async def main():
 tokens=[];checks=[]
 try:
  async with db_mod.session_factory() as db:
   await set_service_context(db)
   self_user=await db.scalar(select(User).where(User.email=='3422878391@qq.com'))
   manager=await db.scalar(select(User).where(User.email=='zhaoqisheng2021@outlook.com'))
   tenant=await db.scalar(select(Tenant).where(Tenant.slug==PLATFORM_TENANT_SLUG))
   assert self_user and manager and tenant
   assert not self_user.is_platform_admin and manager.is_platform_admin
   assert await is_platform_admin_denied(await get_redis(),self_user.id),'old platform privilege not revoked'
   records=[]
   for kind,user in [('self_operated',self_user),('platform_manager',manager)]:
    m=await db.scalar(select(TenantMember).where(TenantMember.user_id==user.id));assert m
    records.append((kind,user.id,m.tenant_id,m.role,user.is_platform_admin))
   merchant=(await db.execute(select(User,TenantMember).join(TenantMember,TenantMember.user_id==User.id).where(User.id.notin_([self_user.id,manager.id]),User.is_platform_admin.is_(False),User.disabled_at.is_(None),TenantMember.tenant_id!=tenant.id,TenantMember.role.in_(['owner','admin'])).limit(1))).first()
   if merchant:
    u,m=merchant;records.append(('merchant',u.id,m.tenant_id,m.role,False))
   self_tid=tenant.id;manager_tid=records[1][2]
  async with httpx.AsyncClient(timeout=35,headers={'User-Agent':'MAP-release-verification/1.0','Cache-Control':'no-cache'}) as client:
   async def request(kind,method,path,expected,token=None,body=None):
    headers={'Authorization':'Bearer '+token} if token else {}
    response=await client.request(method,'https://erp.metaflowing.com'+path,headers=headers,json=body)
    assert response.status_code==expected,(kind,method,path,response.status_code)
    assert 'application/json' in response.headers.get('content-type',''),(path,'not JSON')
    checks.append({'identity':kind,'method':method,'path':path,'status':response.status_code})
    return response.json()
   for kind,uid,tid,role,padm in records:
    token=_issue(uid,tid,role,'access',300,platform_admin=padm);tokens.append(token)
    identity=await request(kind,'GET','/v1/auth/erp-identity',200,token)
    assert identity['account_type']==kind,(kind,'wrong account type')
    exchange=await request(kind,'POST','/v1/auth/erp-session',200,token,{})
    tokens.extend([exchange['access_token'],exchange['refresh_token']])
    assert exchange['account_type']==kind
    token=exchange['access_token']
    if kind=='platform_manager':
     assert exchange['tenants']==[]
     await request(kind,'GET','/v1/platform/shops',200,token)
     await request(kind,'GET','/v1/platform/categories',200,token)
     await request(kind,'GET','/v1/shop/catalog-admin/sale-reviews',200,token)
     await request(kind,'GET','/v1/erp/products',403,token)
     await request(kind,'GET','/v1/support/desk/tickets?scope=store',403,token)
     await request(kind,'GET','/v1/support/desk/tickets?scope=platform',200,token)
     await request(kind,'GET','/v1/platform/coupons',403,token)
     await request(kind,'POST','/v1/platform/products',403,token,{})
     await request(kind,'POST','/v1/auth/erp-session',403,token,{'tenant_id':self_tid})
    else:
     if kind=='self_operated':assert exchange['tenant_id']==self_tid and [t['id'] for t in exchange['tenants']]==[self_tid]
     await request(kind,'GET','/v1/erp/products',200,token)
     await request(kind,'GET','/v1/erp/marketing/overview',200,token)
     await request(kind,'GET','/v1/support/desk/tickets?scope=store',200,token)
     await request(kind,'GET','/v1/support/desk/tickets?scope=platform',403,token)
     await request(kind,'GET','/v1/platform/shops',403,token)
     await request(kind,'POST','/v1/auth/erp-session',403,token,{'tenant_id':manager_tid if kind=='self_operated' else self_tid})
   for path in ['/v1/auth/erp-identity','/v1/erp/products','/v1/support/desk/tickets']:
    await request('anonymous','GET',path,401)
   manifest=json.loads((R/'manifest.json').read_text());semaphore=asyncio.Semaphore(5)
   async def asset(name,digest):
    app,relative=name.split('/',1);host='erp' if app=='frontend' else 'admin'
    async with semaphore:
     response=await client.get(f'https://{host}.metaflowing.com/{host}/{relative}')
    assert response.status_code==200,(name,response.status_code)
    assert (normalized(response.content)==normalized((R/name).read_bytes()) if name.endswith('.html') else hashlib.sha256(response.content).hexdigest()==digest),('asset mismatch',name)
    return {'asset':name,'sha256':digest,'status':200}
   checks.extend(await asyncio.gather(*(asset(n,h) for n,h in manifest.items() if n.startswith(('frontend/','admin/')))))
   for host,path in [('erp','/erp/'),('erp','/erp/stock'),('erp','/erp/customers?tab=support'),('admin','/admin/'),('admin','/admin/login')]:
    response=await client.get(f'https://{host}.metaflowing.com{path}')
    index=R/('frontend' if host=='erp' else 'admin')/'index.html'
    assert response.status_code==200 and normalized(response.content)==normalized(index.read_bytes()),('SPA',host,path,response.status_code)
    checks.append({'host':host,'path':path,'status':200,'spa_match':True})
   for host in ['erp','admin','shop']:
    for path in ['/readyz','/healthz']:
     response=await client.get(f'https://{host}.metaflowing.com{path}');assert response.status_code==200,(host,path,response.status_code)
     assert 'application/json' in response.headers.get('content-type','') and response.json().get('ok') is True,(host,path,'not a healthy JSON response')
     checks.append({'host':host,'path':path,'status':200,'healthy_json':True})
  report={'result':'passed','identities':[r[0] for r in records],'merchant_present':merchant is not None,'checks':checks,'business_mutations':False,'verification_sessions':'platform-issued, revoked after checks'}
  (R/'production-verification.json').write_text(json.dumps(report,indent=2)+'\n')
  print(json.dumps({'result':'passed','identities':report['identities'],'checks':len(checks)}))
 finally:
  for token in tokens:
   c=verify(token);await revoke(c['jti'],c['exp'])
  await (await get_redis()).aclose();await db_mod.engine.dispose()
asyncio.run(main())
