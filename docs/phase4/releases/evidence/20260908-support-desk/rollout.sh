set -euo pipefail
cd /opt/map
r=/opt/map/releases/support-desk-20260908
py() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python map-api:product-types-b475af37-api2 "$@"; }
exec 9>/opt/map/.frontend-release.lock
flock -n 9
[ -s "$r/schema-verification.json" ]
[ ! -e "$r/compose-before.yml" ]
cp docker-compose.override.yml "$r/compose-before.yml"
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-before.txt"
docker cp map-api-1:/srv/MAPstore/static/erp "$r/erp-before"
cp -an "$r/erp-before/." "$r/erp/"
py - "$r" <<'PY'
from pathlib import Path
import sys
r=Path(sys.argv[1]);s=(r/'compose-before.yml').read_text()
a='/opt/map/releases/admin-erp-commerce-20260908/erp:/srv/MAPstore/static/erp:ro';assert s.count(a)==1
s=s.replace(a,str(r)+'/erp:/srv/MAPstore/static/erp:ro')
a='image: map-order:product-types-b475af37';assert s.count(a)==1;s=s.replace(a,'image: map-order:support-desk-20260908')
assert '\n  shop-support:' not in s
s+='\n  shop-support:\n    image: map-support:support-desk-20260908\n'
(r/'compose-after.yml').write_text(s)
PY
docker compose -f docker-compose.yml -f "$r/compose-after.yml" config --quiet
rollback() { cp "$r/compose-before.yml" docker-compose.override.yml; docker compose up -d --no-deps --no-build shop-order shop-support api; }
trap rollback ERR
cmp docker-compose.override.yml "$r/compose-before.yml"
cp "$r/compose-after.yml" docker-compose.override.yml
for service in shop-order shop-support api; do
 docker compose up -d --no-deps --no-build "$service"
 for attempt in $(seq 1 30); do
  status=$(docker inspect "map-$service-1" --format '{{.State.Health.Status}}')
  if [ "$status" = healthy ]; then break; fi
  sleep 2
 done
 [ "$status" = healthy ]
done
docker exec map-shop-support-1 python -c 'from MAPstore.services.shop_support.main import app; assert any(r.path=="/v1/support/desk/tickets" for r in app.routes); print("Support desk routes registered")'
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-after.txt"
py - "$r" <<'PY'
from pathlib import Path
import sys
r=Path(sys.argv[1]);before={s.split()[0]:s for s in (r/'containers-before.txt').read_text().splitlines()};after={s.split()[0]:s for s in (r/'containers-after.txt').read_text().splitlines()};assert set(before)==set(after)
for name,line in before.items():
 if name not in ('/map-api-1','/map-shop-order-1','/map-shop-support-1'):assert after[name]==line,name
print('Only API/Order/Support recreated; other service IDs unchanged')
PY
trap - ERR
echo SUPPORT_ROLLOUT_OK
