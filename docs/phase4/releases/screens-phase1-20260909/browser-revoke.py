import asyncio,json,sys
from app.security.jwt_keys import verify,revoke
from app.infra.redis_client import get_redis
async def main():
 count=0
 for token in set(json.load(sys.stdin)):
  claims=verify(token)
  if claims:
   await revoke(claims['jti'],claims['exp']);count+=1
 print(json.dumps({'revoked_sessions':count}))
 await (await get_redis()).aclose()
asyncio.run(main())
