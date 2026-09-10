set -euo pipefail
cd /opt/map
r=/opt/map/releases/erp-accounts-20260909
py() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python map-api:product-types-b475af37-api2 "$@"; }
exec 9>/opt/map/.frontend-release.lock
flock -n 9
py - "$r" <<'PY'
import hashlib,json,sys
from pathlib import Path
r=Path(sys.argv[1])
for name,digest in json.loads((r/'manifest.json').read_text()).items():
 assert hashlib.sha256((r/name).read_bytes()).hexdigest()==digest,name
print('All uploaded artifact hashes verified')
PY
for service in api support erp catalog; do
 case "$service" in api) container=map-api-1;; *) container="map-shop-$service-1";; esac
 docker inspect "$container" --format '{{.Image}}' > "$r/base-$service.id"
 case "$service" in
 api) docker exec "$container" sha256sum app/api/deps.py app/api/routes_auth.py app/api/routes_internal.py app/api/routes_platform_commerce.py app/infra/service_client.py > "$r/base-$service.sha256";;
 support) docker exec "$container" sha256sum MAPstore/runtime/auth.py MAPstore/services/shop_support/desk_api.py app/infra/service_client.py > "$r/base-$service.sha256";;
 *) docker exec "$container" sha256sum MAPstore/runtime/auth.py app/infra/service_client.py > "$r/base-$service.sha256";;
 esac
done
py - "$r" <<'PY'
import json,sys
from pathlib import Path
r=Path(sys.argv[1]);before=json.loads((r/'source-before.json').read_text())
for service in ['api','support','erp','catalog']:
 for line in (r/f'base-{service}.sha256').read_text().splitlines():
  digest,name=line.split();assert before[f'{service}/{name}']==digest,(service,name)
 source=(r/f'Dockerfile.{service}').read_text().splitlines()
 source[0]='FROM '+(r/f'base-{service}.id').read_text().strip()
 (r/f'Dockerfile.{service}.pinned').write_text('\n'.join(source)+'\n')
print('Running source matches snapshot; image bases pinned')
PY
for service in api support erp catalog; do
 docker build -t "map-$service:erp-accounts-20260909" -f "$r/Dockerfile.$service.pinned" "$r" > "$r/build-$service.log" 2>&1
 echo "BUILT $service"
done
cp docker-compose.override.yml "$r/compose-before.yml"
echo ACCOUNT_IMAGES_BUILT_NO_ROLLOUT
