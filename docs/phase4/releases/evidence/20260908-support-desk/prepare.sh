set -euo pipefail
cd /opt/map
r=/opt/map/releases/support-desk-20260908
py() { docker run --rm -i --network none -v /opt/map:/opt/map -w /opt/map --entrypoint python map-api:product-types-b475af37-api2 "$@"; }
py - "$r" <<'PY'
import sys,json,hashlib
from pathlib import Path
r=Path(sys.argv[1])
for f,h in json.loads((r/'manifest.json').read_text()).items():assert hashlib.sha256((r/f).read_bytes()).hexdigest()==h,f
print('35 release hashes verified')
PY
docker build -t map-support:support-desk-20260908 -f "$r/Dockerfile.support" "$r"
docker build -t map-order:support-desk-20260908 -f "$r/Dockerfile.order" "$r"
umask 077
docker exec map-shop-support-db-1 sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$r/support-before.dump"
docker exec map-shop-support-db-1 sh -c 'createdb -U "$POSTGRES_USER" support_desk_restore_check'
docker exec -i map-shop-support-db-1 sh -c 'pg_restore -U "$POSTGRES_USER" -d support_desk_restore_check --exit-on-error' < "$r/support-before.dump"
docker exec map-shop-support-db-1 sh -c 'psql -U "$POSTGRES_USER" -d support_desk_restore_check -Atc "select count(*) from support_tickets"' > "$r/restore-count.txt"
docker exec map-shop-support-db-1 sh -c 'dropdb -U "$POSTGRES_USER" support_desk_restore_check'
sha256sum "$r/support-before.dump" > "$r/backup.sha256"
docker inspect map-shop-support-db-1 > "$r/db-inspect.private.json"
py - "$r" <<'PY'
import json,sys,os
from pathlib import Path
from urllib.parse import quote
r=Path(sys.argv[1]);p=r/'db-inspect.private.json';e=dict(v.split('=',1) for v in json.loads(p.read_text())[0]['Config']['Env'])
url='postgresql+asyncpg://'+quote(e['POSTGRES_USER'],safe='')+':'+quote(e['POSTGRES_PASSWORD'],safe='')+'@shop-support-db:5432/'+e['POSTGRES_DB']
f=r/'schema.private.env';f.write_text('SUPPORT_DATABASE_ADMIN_URL='+url+'\n');f.chmod(0o600);p.unlink()
PY
trap 'rm -f "$r/schema.private.env" "$r/db-inspect.private.json"' EXIT
docker run --rm --network map_default --env-file "$r/schema.private.env" --entrypoint python map-support:support-desk-20260908 /srv/backend/scripts/support_schema_release.py apply-and-verify | tee "$r/schema-verification.json"
echo BACKUP_RESTORE_SCHEMA_OK
