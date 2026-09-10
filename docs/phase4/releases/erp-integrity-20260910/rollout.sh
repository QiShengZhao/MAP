#!/usr/bin/env bash
set -euo pipefail
cd /opt/map
r=/opt/map/releases/erp-integrity-20260910
exec 9>/opt/map/.frontend-release.lock
flock -n 9
[ ! -e "$r/compose-before.yml" ]
api_base=$(docker inspect map-api-1 --format '{{.Config.Image}}')
py() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python "$api_base" "$@"; }
py - "$r" <<'PY'
from pathlib import Path
import hashlib,json,sys
r=Path(sys.argv[1])
for name,digest in json.loads((r/'manifest.json').read_text()).items():
 assert hashlib.sha256((r/name).read_bytes()).hexdigest()==digest,name
print('PACKAGE_HASHES_OK')
PY
docker exec map-shop-erp-1 sha256sum /srv/backend/MAPstore/services/shop_erp/api.py > "$r/erp-base.sha256"
docker exec map-shop-catalog-1 sha256sum /srv/backend/MAPstore/services/shop_catalog/internal_api.py > "$r/catalog-base.sha256"
py - "$r" <<'PY'
from pathlib import Path
import json,sys
r=Path(sys.argv[1]);base=json.loads((r/'base-hashes.json').read_text())
for service in ('erp','catalog'):
 assert (r/f'{service}-base.sha256').read_text().split()[0]==base[service],f'{service} changed since preflight'
print('SOURCE_BASELINES_OK')
PY
cp docker-compose.override.yml "$r/compose-before.yml"
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-before.txt"
docker inspect map-api-1 --format '{{json .Mounts}}' > "$r/mounts-before.json"
docker cp map-api-1:/srv/MAPstore/static/erp "$r/erp-before"
cp -an "$r/erp-before/." "$r/erp/"
docker build --network none -f "$r/Dockerfile.erp" -t map-erp:integrity-20260910 "$r"
docker build --network none -f "$r/Dockerfile.catalog" -t map-catalog:integrity-20260910 "$r"
py - "$r" <<'PY'
from pathlib import Path
import json,sys
r=Path(sys.argv[1]);s=(r/'compose-before.yml').read_text()
for old,new in [('map-erp:erp-accounts-20260909','map-erp:integrity-20260910'),('map-catalog:erp-accounts-20260909','map-catalog:integrity-20260910')]:
 assert s.count(old)==1,old;s=s.replace(old,new)
mounts=json.loads((r/'mounts-before.json').read_text());m=next(m for m in mounts if m['Destination']=='/srv/MAPstore/static/erp')
old=m['Source']+':/srv/MAPstore/static/erp:ro';assert s.count(old)==1
s=s.replace(old,str(r/'erp')+':/srv/MAPstore/static/erp:ro')
(r/'compose-after.yml').write_text(s)
PY
docker compose -f docker-compose.yml -f "$r/compose-after.yml" config --quiet
rollback() { cp "$r/compose-before.yml" docker-compose.override.yml; docker compose up -d --no-deps --no-build shop-catalog shop-erp api; }
trap rollback ERR
cmp docker-compose.override.yml "$r/compose-before.yml"
cp "$r/compose-after.yml" docker-compose.override.yml
docker compose up -d --no-deps --no-build shop-catalog shop-erp api
for service in map-shop-catalog-1 map-shop-erp-1 map-api-1; do
 for attempt in $(seq 1 30); do
  status=$(docker inspect "$service" --format '{{.State.Health.Status}}')
  if [ "$status" = healthy ]; then break; fi
  sleep 2
 done
 [ "$status" = healthy ]
 docker exec "$service" python -c 'import urllib.request; assert urllib.request.urlopen("http://localhost:8000/readyz").status == 200'
done
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-after.txt"
py - "$r" <<'PY'
from pathlib import Path
import sys
r=Path(sys.argv[1]);a={s.split()[0]:s for s in (r/'containers-before.txt').read_text().splitlines()};b={s.split()[0]:s for s in (r/'containers-after.txt').read_text().splitlines()}
assert set(a)==set(b)
for name,line in a.items():
 if name not in {'/map-api-1','/map-shop-erp-1','/map-shop-catalog-1'}:assert b[name]==line,name
assert a['/map-api-1'].split()[2]==b['/map-api-1'].split()[2]
print('ONLY_REQUESTED_SERVICES_CHANGED')
PY
touch "$r/readiness-passed"
trap - ERR
echo ERP_INTEGRITY_READY_FOR_PUBLIC_VERIFICATION
