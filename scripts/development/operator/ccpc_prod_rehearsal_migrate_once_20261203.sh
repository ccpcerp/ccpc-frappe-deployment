#!/usr/bin/env bash
# Owner-approved one-time migration of the offline production recovery guest only.
set -Eeuo pipefail
umask 077
trap 'echo "STOP: line $LINENO; preserve checkpoint and private logs; do not retry" >&2' ERR
test "$(id -u)" = 0 && test "${SUDO_USER:-}" = ccpc-restore
test "$(cat /sys/class/dmi/id/product_serial)" = CCPC-PROD-REHEARSAL-20261202
test "$(ls /sys/class/net)" = lo
test "$(docker info --format '{{.DockerRootDir}}')" = /var/lib/ccpc-recovery-docker
test "$(docker info --format '{{.Name}}')" = ccpc-recovery
IMAGE=sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3
ROOT=/var/lib/ccpc-recovery-frappe-restore-prod-20261202
SITE=ccpc-restore-prod-20261202.localhost
DB=ccpc_restore_prod_20261202
BENCH=/home/frappe/frappe-bench
MEDIA=/mnt/ccpc-prod-rehearsal-media
CHECK="$ROOT/pre-migrate-20261203"
test "$(docker image inspect --format '{{.Id}}' ccpcerp:phase1-8b05ebe-candidate)" = "$IMAGE"
test "$(docker ps --format '{{.Names}}' | sort)" = "$(printf '%s\n' ccpc-recovery-mariadb ccpc-recovery-redis-cache ccpc-recovery-redis-queue)"
test "$(findmnt -n -o SOURCE --mountpoint "$MEDIA")" = /dev/vdc
case ",$(findmnt -n -o VFS-OPTIONS --mountpoint "$MEDIA")," in *,ro,*) ;; *) exit 1;; esac
test "$(sha256sum "$MEDIA/production-backup.tar" | cut -d ' ' -f1)" = d36f638d2567999658386b36b5f37155e190095e9c8efc6de3abaf2c55628e35
for port in 3306 13000 11000; do
  test "$(ss -lntH "sport = :$port" | awk '{print $4}')" = "127.0.0.1:$port"
done
docker exec ccpc-recovery-mariadb healthcheck.sh --connect --innodb_initialized >/dev/null
test "$(docker exec ccpc-recovery-redis-cache redis-cli -p 13000 PING)" = PONG
test "$(docker exec ccpc-recovery-redis-queue redis-cli -p 11000 PING)" = PONG
python3 - "$ROOT" "$SITE" "$DB" "$MEDIA/production-backup.tar" <<'PY'
import json,sys,tarfile
from pathlib import Path
root,site,db,archive=sys.argv[1:]
p=Path(root)
c=json.loads((p/"sites"/site/"site_config.json").read_text())
common=json.loads((p/"sites/common_site_config.json").read_text())
with tarfile.open(archive) as t:
    orig=json.load(t.extractfile("20261202_134715-ccpcerp_local-site_config_backup.json"))
assert c["db_name"]==c["db_user"]==db and c["db_host"]=="127.0.0.1"
assert c["db_port"]==3306 and c["db_password"]!=orig.get("db_password")
assert c["encryption_key"]==orig["encryption_key"] and c["encryption_key"]
assert c["pause_scheduler"]==c["maintenance_mode"]==1
assert common["pause_scheduler"]==common["maintenance_mode"]==1
assert common["redis_cache"]=="redis://127.0.0.1:13000"
assert common["redis_queue"]=="redis://127.0.0.1:11000"
assert common["redis_socketio"]=="redis://127.0.0.1:13000"
PY
sql(){ docker exec ccpc-recovery-mariadb sh -c 'export MYSQL_PWD="$(cat /run/secrets/mariadb-root)"; exec mariadb -uroot -Nse "$1" "$2"' sh "$1" "$DB"; }
baseline="$(sql 'START TRANSACTION READ ONLY; SELECT CONCAT_WS(",",(SELECT COUNT(*) FROM tabCompany),(SELECT COUNT(*) FROM tabItem),(SELECT COUNT(*) FROM tabWarehouse),(SELECT COUNT(*) FROM tabAccount),(SELECT COUNT(*) FROM tabDepartment),(SELECT COUNT(*) FROM `tabStock Entry`),(SELECT COUNT(*) FROM `tabStock Ledger Entry`),(SELECT COUNT(*) FROM `tabGL Entry`),(SELECT COUNT(*) FROM `tabPurchase Invoice`),(SELECT COUNT(*) FROM `tabSales Invoice`),(SELECT COUNT(*) FROM tabUser),(SELECT COUNT(*) FROM tabSupplier),(SELECT COUNT(*) FROM tabCustomer),(SELECT COUNT(*) FROM `tabCost Center`),(SELECT COUNT(*) FROM tabEmployee),(SELECT COUNT(*) FROM tabFile),(SELECT COUNT(*) FROM `__Auth` WHERE encrypted=1),(SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE="BASE TABLE"),(SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE())); ROLLBACK;')"
test "$baseline" = "4,0,24,716,51,0,0,0,0,0,7,352,0,17,0,3,1,741,16454"
echo "PASS: Guest, candidate, original media, services, configuration and pre-migration counts"
mkdir -m 700 "$CHECK"
printf '%s\n' "$baseline" >"$CHECK/baseline.csv"
docker exec ccpc-recovery-mariadb sh -c 'export MYSQL_PWD="$(cat /run/secrets/mariadb-root)"; exec mariadb-dump -uroot --single-transaction --quick --skip-lock-tables --routines --events --triggers --hex-blob --databases "$1"' sh "$DB" 2>"$CHECK/dump.log" | gzip >"$CHECK/database.sql.gz"
test -s "$CHECK/database.sql.gz"
gzip -t "$CHECK/database.sql.gz"
tar -C "$ROOT" -czf "$CHECK/sites.tar.gz" sites 2>"$CHECK/tar.log"
tar -tzf "$CHECK/sites.tar.gz" >/dev/null
(cd "$CHECK"; sha256sum database.sql.gz sites.tar.gz baseline.csv >SHA256SUMS; sha256sum -c SHA256SUMS >/dev/null)
echo "PASS: Protected pre-migration database and site checkpoint"
test "$(ls /sys/class/net)" = lo
( set -o noclobber; printf '%s\n' "$IMAGE" >"$CHECK/migration.attempted" )
echo "START: One native bench migrate; output retained privately"
docker run --rm --pull=never --network host --read-only --user 1000:1000 \
  --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
  -e FRAPPE_STREAM_LOGGING=1 \
  --mount "type=bind,src=$ROOT/sites,dst=$BENCH/sites" \
  --mount "type=bind,src=$ROOT/logs,dst=$BENCH/logs" \
  --entrypoint /bin/bash -w "$BENCH" "$IMAGE" -c \
  'exec bench --site ccpc-restore-prod-20261202.localhost migrate' \
  </dev/null >"$CHECK/migrate.log" 2>&1
echo "PASS: NATIVE MIGRATION EXITED SUCCESSFULLY"
echo "HOLD: Post-migration reconciliation required; no workers or scheduler started"
