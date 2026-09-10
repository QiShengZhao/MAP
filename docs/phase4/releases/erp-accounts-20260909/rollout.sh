set -euo pipefail
cd /opt/map
r=/opt/map/releases/erp-accounts-20260909
py() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python map-api:product-types-b475af37-api2 "$@"; }
exec 9>/opt/map/.frontend-release.lock
flock -n 9
[ -s "$r/manager-ready.json" ]
[ ! -e "$r/rollout-complete" ]
docker exec map-api-1 python -c 'import json,urllib.request; r=urllib.request.urlopen("http://127.0.0.1:8000/readyz",timeout=20); assert r.status==200 and json.load(r)["ok"] is True; print("Underlying readiness verified before rollout")'
cmp docker-compose.override.yml "$r/compose-before.yml"
for service in api support erp catalog; do
 case "$service" in api) container=map-api-1;; *) container="map-shop-$service-1";; esac
 [ "$(docker inspect "$container" --format '{{.Image}}')" = "$(cat "$r/base-$service.id")" ]
done
py - "$r" <<'PY'
import hashlib,json,sys
from pathlib import Path
r=Path(sys.argv[1])
for name,digest in json.loads((r/'manifest.json').read_text()).items():assert hashlib.sha256((r/name).read_bytes()).hexdigest()==digest,name
assert json.loads((r/'manager-ready.json').read_text())['real_public_management_endpoint']==200
print('Release and account handover gates verified')
PY
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-before.txt"
[ -d "$r/frontend-before" ] || docker cp map-api-1:/srv/MAPstore/static/erp "$r/frontend-before"
[ -d "$r/admin-before" ] || docker cp map-api-1:/srv/backend/app/static/admin "$r/admin-before"
cp -an "$r/frontend-before/." "$r/frontend/"
cp -an "$r/admin-before/." "$r/admin/"
py - "$r" <<'PY'
import copy,sys,yaml
from pathlib import Path
r=Path(sys.argv[1]);before=yaml.safe_load((r/'compose-before.yml').read_text());after=copy.deepcopy(before)
for service,image in [('api','api'),('shop-support','support'),('shop-erp','erp'),('shop-catalog','catalog')]:
 after['services'][service]['image']=f'map-{image}:erp-accounts-20260909'+('-r2' if image=='api' else '')
api=after['services']['api'];volumes=api['volumes']
for target,source in [('/srv/MAPstore/static/erp:ro','frontend'),('/srv/backend/app/static/admin:ro','admin')]:
 found=[i for i,v in enumerate(volumes) if isinstance(v,str) and v.endswith(':'+target)];assert len(found)==1,(target,found)
 volumes[found[0]]=str(r/source)+':'+target
api.setdefault('environment',{})['PLATFORM_ADMIN_EMAILS']='zhaoqisheng2021@outlook.com'
for name,value in before['services'].items():
 if name not in ['api','shop-support','shop-erp','shop-catalog']:assert after['services'][name]==value
(r/'compose-after.yml').write_text(yaml.safe_dump(after,sort_keys=False))
PY
docker compose -f docker-compose.yml -f "$r/compose-after.yml" config --quiet
healthy() {
 for attempt in $(seq 1 45); do
  status=$(docker inspect "map-$1-1" --format '{{.State.Health.Status}}')
  if [ "$status" = healthy ]; then return 0; fi
  sleep 2
 done
 return 1
}
rollback() {
 failure=$?
 trap - ERR
 set +e
 cp "$r/compose-before.yml" docker-compose.override.yml
 docker compose run --rm --no-deps -T -v "$r:/release" --entrypoint python api /release/account-handover.py rollback < /dev/null > "$r/account-rollback.log" 2>&1
 docker compose up -d --no-deps --no-build api shop-support shop-erp shop-catalog
 for svc in api shop-support shop-erp shop-catalog; do healthy "$svc"; done
 echo ACCOUNT_RELEASE_ROLLED_BACK
 exit "${failure:-1}"
}
trap rollback ERR
cmp docker-compose.override.yml "$r/compose-before.yml"
cp "$r/compose-after.yml" docker-compose.override.yml
docker compose up -d --no-deps --no-build api
healthy api
docker compose run --rm --no-deps -T -v "$r:/release" --entrypoint python api /release/account-handover.py activate < /dev/null > "$r/account-activation.log" 2>&1
for service in shop-erp shop-support shop-catalog; do
 docker compose up -d --no-deps --no-build "$service"
 healthy "$service"
done
docker compose run --rm --no-deps -T -v "$r:/release" --entrypoint python api /release/verify.py < /dev/null > "$r/verification.log" 2>&1
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-after.txt"
py - "$r" <<'PY'
import json,sys
from pathlib import Path
r=Path(sys.argv[1]);a={s.split()[0]:s for s in (r/'containers-before.txt').read_text().splitlines()};b={s.split()[0]:s for s in (r/'containers-after.txt').read_text().splitlines()};assert set(a)==set(b)
for name,line in a.items():
 if name not in ('/map-api-1','/map-shop-erp-1','/map-shop-support-1','/map-shop-catalog-1'):assert b[name]==line,name
report=json.loads((r/'production-verification.json').read_text());assert report['result']=='passed'
(r/'rollout-complete').write_text('Verified; only API, ERP, Support, Catalog changed.\n')
print(json.dumps({'result':'passed','checks':len(report['checks']),'identities':report['identities'],'other_services':'unchanged'}))
PY
trap - ERR
echo ERP_ACCOUNT_RELEASE_COMPLETE
