set -euo pipefail
cd /opt/map
r=/opt/map/releases/erp-accounts-20260909
exec 9>/opt/map/.frontend-release.lock
flock -n 9
cmp docker-compose.override.yml "$r/compose-before.yml"
docker run --rm -i --network none -v /opt/map:/opt/map --entrypoint python map-api:product-types-b475af37-api2 - "$r" <<'PY'
import hashlib,json,sys
from pathlib import Path
r=Path(sys.argv[1])
for name,digest in json.loads((r/'manifest.json').read_text()).items():assert hashlib.sha256((r/name).read_bytes()).hexdigest()==digest,name
print('R2 artifact hashes verified')
PY
docker build -t map-api:erp-accounts-20260909-r2 -f "$r/Dockerfile.api.pinned" "$r" > "$r/build-api-r2.log" 2>&1
echo API_R2_BUILT
