import ast,hashlib,json,shutil,tarfile
from pathlib import Path
root=Path('/Users/feifei/MAP'); stage=Path('/tmp/map-accounts-release')
before={}
for service in ['api','support','erp','catalog']:
 dest=stage/service
 if dest.exists():shutil.rmtree(dest)
 dest.mkdir(exist_ok=True)
 with tarfile.open(f'/tmp/map-accounts-{service}-before.tar.gz') as tar:
  assert all((m.isfile() or m.isdir()) and not m.name.startswith('/') and '..' not in Path(m.name).parts for m in tar.getmembers())
  tar.extractall(dest)
 for p in dest.rglob('*.py'):before[f'{service}/{p.relative_to(dest)}']=hashlib.sha256(p.read_bytes()).hexdigest()
def symbol(source,name,decorators=True):
 lines=source.splitlines(True)
 nodes=[n for n in ast.walk(ast.parse(source)) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and n.name==name]
 assert len(nodes)==1,(name,len(nodes))
 n=nodes[0];start=min([n.lineno]+[d.lineno for d in n.decorator_list]) if decorators else n.lineno
 return ''.join(lines[start-1:n.end_lineno])
def transplant(p,local,names,decorators=False):
 s=p.read_text();new=(root/local).read_text()
 for name in names:
  old=symbol(s,name,decorators);replacement=symbol(new,name,decorators)
  assert s.count(old)==1;s=s.replace(old,replacement)
 p.write_text(s)
p=stage/'api/app/api/deps.py';s=p.read_text();old='is_platform_admin=(bool(claims.get("padm")) and not';assert s.count(old)==2;p.write_text(s.replace(old,'is_platform_admin=(bool(claims.get("padm")) and bool(user and user.is_platform_admin) and not'))
p=stage/'api/app/api/routes_auth.py';transplant(p,'backend/app/api/routes_auth.py',['CreateTenantReq','_slugify']);s=p.read_text();s=s.replace('from app.domain.models import (OAuthIdentity,','from app.domain.models import (PLATFORM_TENANT_SLUG, OAuthIdentity,');local=(root/'backend/app/api/routes_auth.py').read_text()
for name in ['erp_identity','ErpSessionIn','erp_session']:s+='\n\n'+symbol(local,name)+'\n'
p.write_text(s)
p=stage/'api/app/api/routes_internal.py';p.write_text(p.read_text()+'\n\n'+symbol((root/'backend/app/api/routes_internal.py').read_text(),'internal_erp_identity')+'\n')
# Capture app/main.py in the API snapshot alongside the five auth/facade files.
p=stage/'api/app/main.py';s=p.read_text();needle='\"/latest-release\", \"/healthz\", \"/favicon\")';assert s.count(needle)==1;p.write_text(s.replace(needle,'\"/latest-release\", \"/healthz\", \"/readyz\", \"/favicon\")'))
transplant(stage/'api/app/api/routes_platform_commerce.py','backend/app/api/routes_platform_commerce.py',['catalog_admin_facade','order_admin_facade','catalog_ops_facade'])
(stage/'api/app/security').mkdir(exist_ok=True);shutil.copy2(root/'backend/app/security/erp_identity.py',stage/'api/app/security/erp_identity.py')
method=symbol((root/'backend/app/infra/service_client.py').read_text(),'erp_identity')
for service in ['api','support','erp','catalog']:
 p=stage/service/'app/infra/service_client.py';s=p.read_text();anchor='    async def user_brief(';assert s.count(anchor)==1;s=s.replace(anchor,method+'\n\n'+anchor);p.write_text(s)
 if service!='api':
  p=stage/service/'MAPstore/runtime/auth.py';s=p.read_text();new=(root/'MAPstore/runtime/auth.py').read_text();a=new.index('    # Tenant ERP operations');b=new.index('    request.state.tenant_id = context.tenant_id',a)
  assert symbol(s,'get_auth').count('    request.state.tenant_id = context.tenant_id')==1
  s=s.replace('    request.state.tenant_id = context.tenant_id',new[a:b]+'    request.state.tenant_id = context.tenant_id',1).replace('from dataclasses import dataclass','from dataclasses import dataclass, replace\nimport re');p.write_text(s)
p=stage/'support/MAPstore/services/shop_support/desk_api.py';s=p.read_text();anchor='    # Legacy unbound tenant inquiries';assert s.count(anchor)==1;s=s.replace(anchor,'    if auth.is_platform_admin:\n        raise HTTPException(403, "platform management accounts must use platform support scope")\n'+anchor);p.write_text(s)
for p in stage.rglob('*.py'):compile(p.read_text(),str(p),'exec')
shutil.copytree(root/'MAPstore/static/erp',stage/'frontend',dirs_exist_ok=True)
shutil.copytree(root/'backend/app/static/admin',stage/'admin',dirs_exist_ok=True)
(stage/'source-before.json').write_text(json.dumps(before,indent=2)+'\n')
for service,base in [('api','map-api:product-types-b475af37-api2'),('support','map-support:shop-buyer-20260909'),('erp','map-erp:sku-infrastructure-20260908'),('catalog','map-catalog:sku-infrastructure-20260908')]:
 (stage/f'Dockerfile.{service}').write_text(f'FROM {base}\nCOPY {service}/ /srv/backend/\nRUN python -c "from pathlib import Path; [p.unlink() for d in (\'/srv/backend/app\',\'/srv/backend/MAPstore/runtime\') for p in Path(d).rglob(\'._*\') if p.is_file()]" && python -m compileall -q /srv/backend/app /srv/backend/MAPstore/runtime\n')
manifest={str(p.relative_to(stage)):hashlib.sha256(p.read_bytes()).hexdigest() for p in stage.rglob('*') if p.is_file() and p.name!='manifest.json'}
(stage/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
print('Prepared',len(manifest),'artifacts; production sources patched narrowly, other code preserved')

# Python tar avoids macOS AppleDouble files and provenance xattrs.
with tarfile.open('/tmp/map-accounts-release.tar.gz', 'w:gz') as archive:
 for path in stage.rglob('*'):
  if path.is_file(): archive.add(path, arcname=str(path.relative_to(stage)), recursive=False)
