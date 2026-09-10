"""Build a narrow release bundle; production source stays on the server."""
import ast
import hashlib
import json
import shutil
import tarfile
from pathlib import Path

root = Path(__file__).resolve().parents[3]
stage = Path('/tmp/map-multistore-upload')
stage.mkdir(exist_ok=True)
spec = {
 'app/domain/models.py': ('backend/app/domain/models.py', ['Tenant']),
 'app/api/routes_auth.py': ('backend/app/api/routes_auth.py', ['erp_session']),
 'app/api/routes_platform.py': ('backend/app/api/routes_platform.py', ['list_tenants', 'list_users', 'CommerceKindReq', 'SelfOperatedMemberReq', 'CreateSelfOperatedStoreReq', 'create_self_operated_store', 'set_commerce_kind', '_grant_self_member', 'grant_self_operated_member', 'revoke_self_operated_member']),
 'app/api/routes_platform_commerce.py': ('backend/app/api/routes_platform_commerce.py', ['_shop_public', 'admin_list_shops']),
 'app/main.py': ('backend/app/main.py', ['bootstrap_platform_tenant']),
 'app/infra/service_client.py': ('backend/app/infra/service_client.py', ['platform_tenant_id']),
}
def symbol(source, name):
 nodes = [n for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name]
 assert len(nodes) == 1, (name, len(nodes))
 n = nodes[0]
 return ''.join(source.splitlines(True)[min([n.lineno] + [d.lineno for d in n.decorator_list])-1:n.end_lineno])
payload = {target: {name: symbol((root/local).read_text(), name) for name in names} for target,(local,names) in spec.items()}
(stage/'symbols.json').write_text(json.dumps(payload))
shutil.copy2(root/'backend/app/security/erp_identity.py', stage/'erp_identity.py')
shutil.copy2(root/'backend/alembic/versions/20260909_0192_tenant_commerce_kind.py', stage/'migration.py')
shutil.copy2(root/'docs/phase4/releases/erp-accounts-20260909/verify.py', stage/'verify.py')
shutil.copytree(root/'MAPstore/static/erp', stage/'frontend', dirs_exist_ok=True)
shutil.copytree(root/'backend/app/static/admin', stage/'admin', dirs_exist_ok=True)
shutil.copy2(root/'docs/phase4/releases/multistore-prepare.py', stage/'prepare.py')
shutil.copy2(root/'docs/phase4/releases/multistore-migrate.py', stage/'migrate.py')
(stage/'manifest.json').write_text(json.dumps({str(p.relative_to(stage)):hashlib.sha256(p.read_bytes()).hexdigest() for p in stage.rglob('*') if p.is_file() and p.name!='manifest.json'},indent=2))
with tarfile.open('/tmp/map-multistore-upload.tar.gz','w:gz') as archive:
 for p in stage.rglob('*'):
  if p.is_file(): archive.add(p,arcname=str(p.relative_to(stage)),recursive=False)
print('Release package prepared')
