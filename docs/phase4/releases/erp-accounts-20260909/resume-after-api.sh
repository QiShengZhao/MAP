set -euo pipefail
cd /opt/map
r=/opt/map/releases/erp-accounts-20260909
py() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python map-api:product-types-b475af37-api2 "$@"; }
exec 9>/opt/map/.frontend-release.lock
flock -n 9
cmp docker-compose.override.yml "$r/compose-after.yml"
[ "$(docker inspect map-api-1 --format '{{.Config.Image}}')" = map-api:erp-accounts-20260909 ]
for service in support erp catalog; do
 [ "$(docker inspect "map-shop-$service-1" --format '{{.Image}}')" = "$(cat "$r/base-$service.id")" ]
done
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
