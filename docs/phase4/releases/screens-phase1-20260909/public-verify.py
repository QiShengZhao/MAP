"""Read-only release gates for real public entry points and immutable assets."""
import asyncio,hashlib,json,re
from pathlib import Path
import httpx

def normalized(body):
 text=body.decode();text=re.sub(r'<script[^>]+src="https://static\.cloudflareinsights\.com/[^"<>]+"[^>]*></script>','',text)
 return re.sub(r'>\s+<','><',text).strip()
async def main():
 manifest=json.loads(Path('/tmp/screens-manifest.json').read_text());results=[]
 roots={'erp':Path('/srv/MAPstore/static/erp'),'admin':Path('/srv/backend/app/static/admin')}
 async with httpx.AsyncClient(timeout=40,headers={'Cache-Control':'no-cache','User-Agent':'MAP-screen-release/1.0'}) as client:
  semaphore=asyncio.Semaphore(4)
  async def check(name,digest):
   app,relative=name.split('/',1)
   async with semaphore:r=await client.get(f'https://{app}.metaflowing.com/{app}/{relative}')
   assert r.status_code==200,(name,r.status_code)
   if relative=='index.html':assert normalized(r.content)==normalized((roots[app]/relative).read_bytes()),name
   else:assert hashlib.sha256(r.content).hexdigest()==digest,(name,'hash mismatch')
   results.append({'path':name,'status':r.status_code,'verified':'normalized-html' if relative=='index.html' else 'sha256'})
  await asyncio.gather(*(check(name,digest) for name,digest in manifest.items()))
  for app in roots:
   for path in [f'/{app}/screen',f'/{app}/login',f'/{app}/']:
    r=await client.get(f'https://{app}.metaflowing.com{path}');assert r.status_code==200,(path,r.status_code)
    assert normalized(r.content)==normalized((roots[app]/'index.html').read_bytes()),(path,'wrong SPA')
    results.append({'host':app,'path':path,'status':200})
  for path in ['/healthz','/readyz']:
   r=await client.get('https://admin.metaflowing.com'+path);assert r.status_code==200,(path,r.status_code);results.append({'path':path,'status':200})
  for host,path in [('admin','/v1/platform/overview'),('erp','/v1/erp/stats/overview')]:
   r=await client.get(f'https://{host}.metaflowing.com'+path);assert r.status_code==401,(path,r.status_code);results.append({'path':path,'anonymous_status':401})
 print(json.dumps({'passed':len(results),'checks':results},indent=2))
asyncio.run(main())
