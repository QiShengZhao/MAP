#!/usr/bin/env bash
set -euo pipefail
cd /opt/map
r=/opt/map/releases/screens-phase1-20260909
exec 9>/opt/map/.frontend-release.lock
flock -n 9
[ ! -e "$r/compose-before.yml" ]
base=$(docker inspect map-api-1 --format '{{.Config.Image}}')
py() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python "$base" "$@"; }
py - "$r" <<'PY'
import hashlib,json,sys
from pathlib import Path
r=Path(sys.argv[1])
for name,digest in json.loads((r/'manifest.json').read_text()).items():
 assert hashlib.sha256((r/name).read_bytes()).hexdigest()==digest,name
print('UPLOAD_HASHES_OK')
PY
cp docker-compose.override.yml "$r/compose-before.yml"
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-before.txt"
docker inspect map-api-1 --format '{{json .Mounts}}' > "$r/mounts-before.json"
docker cp map-api-1:/srv/backend/app/static/admin "$r/admin-before"
docker cp map-api-1:/srv/MAPstore/static/erp "$r/erp-before"
# Retain old hashed assets for open tabs; never replace the new index.
cp -an "$r/admin-before/." "$r/admin/"
cp -an "$r/erp-before/." "$r/erp/"
py - "$r" <<'PY'
import json,sys
from pathlib import Path
r=Path(sys.argv[1]);s=(r/'compose-before.yml').read_text();mounts=json.loads((r/'mounts-before.json').read_text())
for name,destination in [('admin','/srv/backend/app/static/admin'),('erp','/srv/MAPstore/static/erp')]:
 rows=[m for m in mounts if m['Destination']==destination];assert len(rows)==1 and rows[0]['Type']=='bind'
 old=rows[0]['Source']+':'+destination+':ro';new=str(r/name)+':'+destination+':ro'
 assert s.count(old)==1,(name,'mount missing or ambiguous');s=s.replace(old,new)
(r/'compose-after.yml').write_text(s)
PY
docker compose -f docker-compose.yml -f "$r/compose-after.yml" config --quiet
rollback() { cp "$r/compose-before.yml" docker-compose.override.yml; docker compose up -d --no-deps --no-build api; }
trap rollback ERR
cmp docker-compose.override.yml "$r/compose-before.yml"
cp "$r/compose-after.yml" docker-compose.override.yml
docker compose up -d --no-deps --no-build api
for attempt in $(seq 1 30); do
 status=$(docker inspect map-api-1 --format '{{.State.Health.Status}}')
 if [ "$status" = healthy ]; then break; fi
 sleep 2
done
[ "$status" = healthy ]
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-after.txt"
py - "$r" <<'PY'
from pathlib import Path
import sys
r=Path(sys.argv[1]);a={s.split()[0]:s for s in (r/'containers-before.txt').read_text().splitlines()};b={s.split()[0]:s for s in (r/'containers-after.txt').read_text().splitlines()};assert set(a)==set(b)
for name,value in a.items():
 if name!='/map-api-1':assert b[name]==value,name
assert a['/map-api-1'].split()[2]==b['/map-api-1'].split()[2],'API image changed'
print('CONTAINERS_AND_IMAGE_GATE_OK')
PY
# Public verification is part of the rollback-protected release gate.
docker cp "$r/public-verify.py" map-api-1:/tmp/screens-public-verify.py
docker cp "$r/manifest.json" map-api-1:/tmp/screens-manifest.json
docker exec -w /srv/backend map-api-1 python /tmp/screens-public-verify.py > "$r/public-verification.json"
touch "$r/rollout-complete"
trap - ERR
echo SCREENS_PHASE1_ROLLOUT_OK
