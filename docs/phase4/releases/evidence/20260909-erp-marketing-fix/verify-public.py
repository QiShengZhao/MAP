import concurrent.futures,hashlib,json,time,urllib.request,urllib.error,re
from pathlib import Path
r=Path('/opt/map/releases/erp-marketing-fix-20260909')
manifest={k:v for k,v in json.loads((r/'manifest.json').read_text()).items() if k.startswith('erp/')}
def fetch(url):
 req=urllib.request.Request(url,headers={'Cache-Control':'no-cache','User-Agent':'MAP-release-verification/1.0'})
 for attempt in range(3):
  try:
   with urllib.request.urlopen(req,timeout=20) as response:return response.status,response.read()
  except urllib.error.HTTPError as e:return e.code,e.read()
  except Exception:
   if attempt==2:raise
   time.sleep(1)
def normalize_html(body):
 # Cloudflare injects its analytics module for some User-Agents.
 s=body.decode()
 s=re.sub(r'<script type="module" src="https://static\.cloudflareinsights\.com/beacon\.min\.js/[^"<>]+"[^>]*></script>', '', s)
 return re.sub(r'>\s+<','><',s).strip()
def check_file(item):
 name,digest=item;app=name.split('/')[0];url=f'https://{app}.metaflowing.com/{name}'
 status,body=fetch(url);assert status==200,(url,status)
 assert (normalize_html(body)==normalize_html((r/name).read_bytes()) if name.endswith('.html') else hashlib.sha256(body).hexdigest()==digest),('hash mismatch',url)
 return {'url':url,'status':status,'sha256':digest}
with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:checks=list(pool.map(check_file,manifest.items()))
for route in ['/erp/marketing','/erp/marketing?tab=coupons','/erp/marketing?tab=platform-coupons']:
 url='https://erp.metaflowing.com'+route
 status,body=fetch(url);assert status==200 and normalize_html(body)==normalize_html((r/'erp/index.html').read_bytes()),(url,status)
 checks.append({'url':url,'status':status,'spa_index_match':True})
for host in ['erp']:
 for route in ['/readyz','/healthz']:
  url=f'https://{host}.metaflowing.com{route}';status,_=fetch(url);assert status==200,(url,status);checks.append({'url':url,'status':status})
 for route in ['/v1/erp/marketing/overview','/v1/erp/marketing/campaigns']:
  url=f'https://{host}.metaflowing.com{route}';status,_=fetch(url);assert status in [401,403],(url,status);checks.append({'url':url,'status':status,'anonymous_denied':True})
(r/'public-verification.json').write_text(json.dumps({'release':r.name,'checks':checks,'result':'passed'},indent=2)+'\n')
print(json.dumps({'asset_hashes':len(manifest),'deep_links':3,'health_checks':2,'anonymous_permission_checks':2,'result':'passed'}))
