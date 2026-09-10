#!/usr/bin/env bash
set -euo pipefail
cd /opt/map
r=${1:-/opt/map/releases/erp-integrity-ui-20260910}
exec 9>/opt/map/.frontend-release.lock
flock -n 9
[ ! -e "$r/compose-before.yml" ]
base=$(docker inspect map-api-1 --format '{{.Config.Image}}')
py() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python "$base" "$@"; }
cp docker-compose.override.yml "$r/compose-before.yml"
docker cp map-api-1:/srv/MAPstore/static/erp "$r/erp-before"
py - "$r" <<'PY'
from pathlib import Path
import hashlib,json,sys
r=Path(sys.argv[1])
for name,digest in json.loads((r/'manifest.json').read_text()).items():
 assert hashlib.sha256((r/name).read_bytes()).hexdigest()==digest,name
s=(r/'compose-before.yml').read_text()
previous={'erp-integrity-ui-20260910':'erp-integrity-20260910','erp-integrity-ui2-20260910':'erp-integrity-ui-20260910','erp-integrity-ui3-20260910':'erp-integrity-ui2-20260910'}[r.name]
old=f'/opt/map/releases/{previous}/erp:/srv/MAPstore/static/erp:ro'
assert s.count(old)==1
(r/'compose-after.yml').write_text(s.replace(old,str(r/'erp')+':/srv/MAPstore/static/erp:ro'))
PY
cp -an "$r/erp-before/." "$r/erp/"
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
docker exec map-api-1 python -c 'import urllib.request; assert urllib.request.urlopen("http://localhost:8000/readyz").status==200'
trap - ERR
echo ERP_INTEGRITY_UI_READY
