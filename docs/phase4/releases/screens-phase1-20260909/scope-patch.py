"""Patch only two authorized read entry points on the exact production snapshot."""
import ast,hashlib,json
from pathlib import Path
r=Path('/release');manifest={}
for filename,symbol in [('routes_platform.py','overview'),('routes_platform_commerce.py','admin_list_shops')]:
 p=r/filename;s=p.read_text();before=hashlib.sha256(s.encode()).hexdigest();tree=ast.parse(s)
 nodes=[n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name==symbol];assert len(nodes)==1
 n=nodes[0];assert not any(isinstance(x,ast.Name) and x.id=='set_service_context' for x in ast.walk(n)),'already patched'
 first=n.body[1] if isinstance(n.body[0],ast.Expr) and isinstance(n.body[0].value,ast.Constant) and isinstance(n.body[0].value.value,str) else n.body[0]
 lines=s.splitlines(True);idx=first.lineno-1
 insert='    # padm is validated before this cross-tenant read receives RLS service context.\n    from app.infra.db import set_service_context\n    await set_service_context(db)\n'
 updated=''.join(lines[:idx])+insert+''.join(lines[idx:]);compile(updated,str(p),'exec');p.write_text(updated)
 manifest[filename]={'before_sha256':before,'after_sha256':hashlib.sha256(updated.encode()).hexdigest(),'symbol':symbol}
(r/'patch-manifest.json').write_text(json.dumps(manifest,indent=2))
(r/'Dockerfile').write_text('FROM '+(r/'base-image.txt').read_text().strip()+'\nCOPY routes_platform.py /srv/backend/app/api/routes_platform.py\nCOPY routes_platform_commerce.py /srv/backend/app/api/routes_platform_commerce.py\nRUN python -m py_compile /srv/backend/app/api/routes_platform.py /srv/backend/app/api/routes_platform_commerce.py\n')
print('Two read handlers patched; all other production source retained')
