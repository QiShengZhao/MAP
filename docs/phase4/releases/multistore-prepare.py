import ast, hashlib, json, shutil
from pathlib import Path
r=Path('/release')
for name,digest in json.loads((r/'manifest.json').read_text()).items():
 assert hashlib.sha256((r/name).read_bytes()).hexdigest()==digest,name
shutil.copytree(r/'snapshot/app',r/'patch/app',dirs_exist_ok=True)
for target,symbols in json.loads((r/'symbols.json').read_text()).items():
 p=r/'patch'/target
 source=p.read_text()
 for name,replacement in symbols.items():
  nodes=[n for n in ast.walk(ast.parse(source)) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and n.name==name]
  assert len(nodes)<=1,(target,name)
  if nodes:
   n=nodes[0];lines=source.splitlines(True);start=min([n.lineno]+[d.lineno for d in n.decorator_list])-1
   source=''.join(lines[:start])+replacement+'\n'+''.join(lines[n.end_lineno:])
  else: source+='\n\n'+replacement+'\n'
 if target.endswith('/models.py'):source='from sqlalchemy import CheckConstraint\n'+source
 if target.endswith('/routes_platform.py'):source='import re\nfrom pydantic import field_validator\nfrom app.domain.models import TenantPolicy\n'+source
 compile(source,str(p),'exec');p.write_text(source)
shutil.copy2(r/'erp_identity.py',r/'patch/app/security/erp_identity.py')
base=(r/'base-api.id').read_text().strip()
(r/'Dockerfile').write_text(f'FROM {base}\nCOPY patch/app /srv/backend/app\nRUN python -m compileall -q /srv/backend/app\n')
print('Production snapshot patched; base image pinned')
