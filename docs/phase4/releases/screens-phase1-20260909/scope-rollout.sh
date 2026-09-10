#!/usr/bin/env bash
set -euo pipefail
cd /opt/map
r=/opt/map/releases/screens-phase1-20260909/scope-fix
exec 9>/opt/map/.frontend-release.lock
flock -n 9
[ ! -e "$r/compose-before.yml" ]
base=$(docker inspect map-api-1 --format '{{.Image}}')
echo "$base" > "$r/base-image.txt"
docker cp map-api-1:/srv/backend/app/api/routes_platform.py "$r/routes_platform.py"
docker cp map-api-1:/srv/backend/app/api/routes_platform_commerce.py "$r/routes_platform_commerce.py"
cp docker-compose.override.yml "$r/compose-before.yml"
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-before.txt"
docker run --rm --network none -v "$r:/release" --entrypoint python "$base" /release/scope-patch.py
docker build --network none -t map-api:screens-phase1-20260909 "$r"
docker run --rm --network none -v "$r:/release" --entrypoint python "$base" -c 'from pathlib import Path;r=Path("/release");s=(r/"compose-before.yml").read_text();old="image: map-api:erp-multistore-20260909";assert s.count(old)==1;(r/"compose-after.yml").write_text(s.replace(old,"image: map-api:screens-phase1-20260909"))'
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
docker cp "$r/scope-verify.py" map-api-1:/tmp/screens-scope-verify.py
docker exec -w /srv/backend map-api-1 python /tmp/screens-scope-verify.py > "$r/scope-verification.json"
docker cp /opt/map/releases/screens-phase1-20260909/public-verify.py map-api-1:/tmp/screens-public-verify.py
docker cp /opt/map/releases/screens-phase1-20260909/manifest.json map-api-1:/tmp/screens-manifest.json
docker exec -w /srv/backend map-api-1 python /tmp/screens-public-verify.py > "$r/public-verification.json"
docker inspect $(docker ps -q) --format '{{.Name}} {{.Id}} {{.Config.Image}}' > "$r/containers-after.txt"
docker run --rm --network none -v "$r:/release" --entrypoint python "$base" -c 'from pathlib import Path;r=Path("/release");a={s.split()[0]:s for s in (r/"containers-before.txt").read_text().splitlines()};b={s.split()[0]:s for s in (r/"containers-after.txt").read_text().splitlines()};assert set(a)==set(b);assert all(b[n]==v for n,v in a.items() if n!="/map-api-1");print("OTHER_SERVICES_UNCHANGED")'
touch "$r/rollout-complete"
trap - ERR
echo SCREENS_GLOBAL_SCOPE_ROLLOUT_OK
