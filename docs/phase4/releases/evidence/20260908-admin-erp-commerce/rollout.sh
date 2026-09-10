set -euo pipefail
cd /opt/map
python3() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python map-api:product-types-b475af37-api2 "$@"; }
exec 9>/opt/map/.frontend-release.lock
flock -n 9
release=/opt/map/releases/admin-erp-commerce-20260908
[ -f "$release/manifest.json" ]
[ ! -e "$release/compose-before.yml" ]
python3 - "$release" <<'PY'
import hashlib,json,sys
from pathlib import Path
r=Path(sys.argv[1]); manifest=json.loads((r/'manifest.json').read_text())
for name,digest in manifest.items():
 assert hashlib.sha256((r/name).read_bytes()).hexdigest()==digest,name
print('Uploaded asset hashes verified:',len(manifest))
PY
cp docker-compose.override.yml "$release/compose-before.yml"
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$release/containers-before.txt"
docker cp map-api-1:/srv/backend/app/static/admin "$release/admin-before"
docker cp map-api-1:/srv/MAPstore/static/erp "$release/erp-before"
# Retain immutable old bundles so already-open tabs can finish using their version.
cp -an "$release/admin-before/." "$release/admin/"
cp -an "$release/erp-before/." "$release/erp/"
python3 - "$release" <<'PY'
from pathlib import Path
import sys
r=Path(sys.argv[1]);p=Path('docker-compose.override.yml');s=p.read_text()
old='      - /opt/map/releases/sku-infrastructure-20260908/erp:/srv/MAPstore/static/erp:ro'
assert s.count(old)==1,'ERP mount changed concurrently; stop release'
s=s.replace(old,f'      - {r}/erp:/srv/MAPstore/static/erp:ro\n      - {r}/admin:/srv/backend/app/static/admin:ro')
(r/'compose-after.yml').write_text(s)
PY
docker compose -f docker-compose.yml -f "$release/compose-after.yml" config --quiet
rollback() {
  cp "$release/compose-before.yml" docker-compose.override.yml
  docker compose up -d --no-deps --no-build api
}
trap 'rollback' ERR
cp "$release/compose-after.yml" docker-compose.override.yml
docker compose up -d --no-deps --no-build api
for attempt in $(seq 1 30); do
 status=$(docker inspect map-api-1 --format '{{.State.Health.Status}}')
 if [ "$status" = healthy ]; then break; fi
 sleep 2
done
[ "$status" = healthy ]
docker exec map-api-1 python -c 'import urllib.request; r=urllib.request.urlopen("http://127.0.0.1:8000/readyz"); assert r.status==200; print("API readiness: 200")'
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$release/containers-after.txt"
python3 - "$release" <<'PY'
from pathlib import Path
import sys
r=Path(sys.argv[1]);before={s.split()[0]:s for s in (r/'containers-before.txt').read_text().splitlines()};after={s.split()[0]:s for s in (r/'containers-after.txt').read_text().splitlines()}
assert set(before)==set(after)
for name,line in before.items():
 if name!='/map-api-1':assert after[name]==line,name
print('Only API container recreated; all other service IDs unchanged')
PY
trap - ERR
printf 'ROLLOUT_OK\n'
