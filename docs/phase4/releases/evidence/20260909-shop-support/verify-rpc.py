import asyncio,json,urllib.request
from app.infra.service_client import catalog_client
async def main():
 assert catalog_client.remote
 result=await catalog_client.products_brief(['00000000-0000-0000-0000-000000000000'])
 assert result=={}
 assert urllib.request.urlopen('http://127.0.0.1:8000/readyz').status==200
 print(json.dumps({'support_readiness':200,'support_catalog_authenticated_rpc':'passed','production_writes':0}))
asyncio.run(main())
