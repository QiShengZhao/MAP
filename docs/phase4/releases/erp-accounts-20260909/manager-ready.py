import asyncio,json
from pathlib import Path
import httpx
from sqlalchemy import select
from app.domain.models import User,TenantMember
from app.infra import db as db_mod
from app.infra.db import set_service_context
from app.security.jwt_keys import _issue,verify,revoke
from app.infra.redis_client import get_redis
async def main():
 token=None
 try:
  async with db_mod.session_factory() as db:
   await set_service_context(db)
   u=await db.scalar(select(User).where(User.email=='zhaoqisheng2021@outlook.com'))
   assert u and u.is_platform_admin and not u.disabled_at
   m=await db.scalar(select(TenantMember).where(TenantMember.user_id==u.id));assert m
   token=_issue(u.id,m.tenant_id,m.role,'access',120,platform_admin=True)
  async with httpx.AsyncClient(timeout=30) as client:
   r=await client.get('https://admin.metaflowing.com/v1/platform/shops',headers={'Authorization':'Bearer '+token})
   assert r.status_code==200,('management authorization failed',r.status_code)
  result={'manager':'zhaoqisheng2021@outlook.com','real_public_management_endpoint':200,'session':'platform-issued 120 second verification session; revoked after check'}
  Path('/release/manager-ready.json').write_text(json.dumps(result,indent=2)+'\n')
  print(json.dumps(result))
 finally:
  if token:
   claims=verify(token);await revoke(claims['jti'],claims['exp'])
  await (await get_redis()).aclose()
  await db_mod.engine.dispose()
asyncio.run(main())
