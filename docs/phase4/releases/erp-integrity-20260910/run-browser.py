"""Use the previously authorized five-minute existing ERP-account smoke session."""
import json,os,shlex,subprocess,sys,tempfile
from pathlib import Path
base=Path(__file__).resolve().parent
ssh=[sys.executable,'/tmp/map-commerce-ssh.py']
issue=(base.parent/'screens-phase1-20260909/browser-sessions.py').read_text()
issue=issue.replace("[('admin',admin),('erp',erp)]", "[('erp',erp)]")
result=subprocess.run(ssh+['docker exec -i -w /srv/backend map-api-1 python -'],input=issue,capture_output=True,text=True)
if result.returncode:raise RuntimeError('Unable to issue authorized temporary ERP smoke session; no credentials logged')
sessions=json.loads(result.stdout)
out=base/'evidence';out.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix='erp-integrity-private-') as directory:
 p=Path(directory)/'session.json';p.write_text(json.dumps(sessions));p.chmod(0o600)
 try:
  run=subprocess.run(['node',str(base/'browser-verify.cjs'),str(p),str(out)],env=dict(os.environ,MAP_PLAYWRIGHT_MODULE='/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright'))
 finally:
  tokens=[s['accessToken'] for s in sessions.values()]
  if Path(str(p)+'.revoke').exists():tokens+=json.loads(Path(str(p)+'.revoke').read_text())
  script=(base.parent/'screens-phase1-20260909/browser-revoke.py').read_text()
  revoked=subprocess.run(ssh+['docker exec -i -w /srv/backend map-api-1 python -c '+shlex.quote(script)],input=json.dumps(tokens),capture_output=True,text=True)
  if revoked.returncode:raise RuntimeError('Temporary session revocation failed')
  (out/'revocation.json').write_text(revoked.stdout)
  print('Temporary ERP verification sessions revoked')
 if run.returncode:sys.exit(run.returncode)
