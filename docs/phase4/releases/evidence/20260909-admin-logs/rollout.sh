set -euo pipefail
cd /opt/map
r=/opt/map/releases/admin-logs-20260909
py() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python map-api:product-types-b475af37-api2 "$@"; }
exec 9>/opt/map/.frontend-release.lock
flock -n 9
[ ! -e "$r/compose-before.yml" ]
py - "$r" <<'PY'
import hashlib,json,sys
from pathlib import Path
r=Path(sys.argv[1])
for f,h in json.loads((r/'manifest.json').read_text()).items():assert hashlib.sha256((r/f).read_bytes()).hexdigest()==h,f
print('Admin upload hashes verified')
PY
cp docker-compose.override.yml "$r/compose-before.yml"
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-before.txt"
docker cp map-api-1:/srv/backend/app/static/admin "$r/admin-before"
cp -an "$r/admin-before/." "$r/admin/"
py - "$r" <<'PY'
from pathlib import Path
import sys
r=Path(sys.argv[1]);s=(r/'compose-before.yml').read_text();old='/opt/map/releases/admin-erp-commerce-20260908/admin:/srv/backend/app/static/admin:ro';assert s.count(old)==1
(r/'compose-after.yml').write_text(s.replace(old,str(r)+'/admin:/srv/backend/app/static/admin:ro'))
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
print('Only API recreated; other services unchanged')
PY
trap - ERR
echo ADMIN_LOGS_ROLLOUT_OK
