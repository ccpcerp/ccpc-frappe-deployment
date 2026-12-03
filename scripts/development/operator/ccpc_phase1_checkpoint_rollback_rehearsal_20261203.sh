#!/usr/bin/env bash
# Step 6D-2: disposable offline checkpoint restoration, never live rollback.
set -Eeuo pipefail
umask 077
trap 'echo "STOP: line $LINENO; preserve isolated objects and private logs; do not retry blindly" >&2' ERR
test "$(id -u)" = 0
test "$SUDO_USER" = ccpc-restore
test "$(hostname -s)" = ccpc-recovery
test "$(cat /sys/class/dmi/id/product_serial)" = CCPC-PROD-REHEARSAL-20261202
test "$(ls /sys/class/net)" = lo
test "$(docker info --format '{{.Name}}')" = ccpc-recovery
test "$(docker info --format '{{.DockerRootDir}}')" = /var/lib/ccpc-recovery-docker
ROOT=/var/lib/ccpc-recovery-frappe-restore-prod-20261202
CHECK="$ROOT/pre-migrate-20261203"
WORK=/var/lib/ccpc-recovery-phase1-rollback-20261203-v2
MEDIA=/mnt/ccpc-prod-rehearsal-media
SITE=ccpc-restore-prod-20261202.localhost
DB=ccpc_restore_prod_20261202
IMAGE=sha256:0584f8a9edf68610996bd212f9fa3c45fe4fb85f53f1569de3311a15990227b6
CTR=ccpc-rollback-proof-mariadb-20261203
VOL=ccpc-rollback-proof-data-20261203
LABEL=ccpc.rollback-proof=20261203
test "$(docker image inspect --format '{{.Id}}' mariadb:11.8)" = "$IMAGE"
test "$(docker ps --format '{{.Names}}' | sort)" = "$(printf '%s\n' ccpc-recovery-mariadb ccpc-recovery-redis-cache ccpc-recovery-redis-queue)"
snapshot(){ docker inspect --format '{{.Id}} {{.Image}} {{.State.StartedAt}} {{.State.Running}}' ccpc-recovery-mariadb ccpc-recovery-redis-cache ccpc-recovery-redis-queue; }
before="$(snapshot)"
test ! -e "$WORK" && test ! -L "$WORK"
test -z "$(docker ps -a --filter "name=^/$CTR$" --format '{{.ID}}')"
test -z "$(docker volume ls --filter "name=^$VOL$" --format '{{.Name}}')"
test "$(findmnt -n -o SOURCE --mountpoint "$MEDIA")" = /dev/vdc
case ",$(findmnt -n -o VFS-OPTIONS --mountpoint "$MEDIA")," in *,ro,*) ;; *) exit 1;; esac
test "$(sha256sum "$MEDIA/production-backup.tar" | cut -d ' ' -f1)" = d36f638d2567999658386b36b5f37155e190095e9c8efc6de3abaf2c55628e35
(cd "$CHECK"; sha256sum -c SHA256SUMS)
gzip -t "$CHECK/database.sql.gz"
test "$(cat "$CHECK/baseline.csv")" = "4,0,24,716,51,0,0,0,0,0,7,352,0,17,0,3,1,741,16454"
test -f "$CHECK/migration.attempted"
echo "PASS: Offline guest, exact image, checkpoint and unused targets"
mkdir -m 700 "$WORK"
# Only regular files/directories; unexpected links or special entries stop.
# Never extract into the migrated recovery site or an existing target.
python3 - "$CHECK/sites.tar.gz" "$WORK" "$SITE" "$DB" "$MEDIA/production-backup.tar" >"$WORK/site-restore.log" 2>&1 <<'PY'
import hashlib,json,os,sys,tarfile
from pathlib import Path
archive,work,site,db,media=sys.argv[1:]
work=Path(work)
with tarfile.open(archive,"r:gz") as tf:
    members=tf.getmembers()
    seen=set()
    for m in members:
        parts=m.name.split("/")
        assert parts[0]=="sites" and all(p not in ("",".","..") for p in parts)
        assert not m.name.startswith("/") and (m.isdir() or m.isfile())
        assert m.name not in seen and not (m.mode & 0o7000)
        seen.add(m.name)
    assert "sites/"+site+"/site_config.json" in seen and "sites/common_site_config.json" in seen
    tf.extractall(work,members=members,filter="fully_trusted")
    count=0
    for m in members:
        p=work/m.name
        s=p.lstat()
        assert s.st_uid==m.uid and s.st_gid==m.gid and s.st_mode & 0o777==m.mode & 0o777
        if m.isfile():
            assert p.is_file() and not p.is_symlink()
            with p.open("rb") as f,tf.extractfile(m) as g:
                assert hashlib.file_digest(f,"sha256").digest()==hashlib.file_digest(g,"sha256").digest()
            count+=1
        else:
            assert p.is_dir() and not p.is_symlink()
    assert {str(p.relative_to(work)) for p in (work/"sites").rglob("*")} | {"sites"} == seen
c=json.loads((work/"sites"/site/"site_config.json").read_text())
common=json.loads((work/"sites/common_site_config.json").read_text())
with tarfile.open(media) as tf:
    original=json.load(tf.extractfile("20261202_134715-ccpcerp_local-site_config_backup.json"))
    assert c["encryption_key"]==original["encryption_key"] and c["encryption_key"]
    assert c["db_password"]!=original["db_password"]
    for kind,suffix in (("public","files.tar"),("private","private-files.tar")):
        with tarfile.open(fileobj=tf.extractfile("20261202_134715-ccpcerp_local-"+suffix)) as files:
            for m in files:
                if not m.isfile(): continue
                parts=m.name.split("/")
                assert not m.name.startswith("/") and ".." not in parts
                rel=parts[2:]
                assert len(rel)>=3 and rel[:2]==[kind,"files"]
                assert all(p not in ("",".","..") for p in rel)
                with (work/"sites"/site/Path(*rel)).open("rb") as f,files.extractfile(m) as g:
                    assert hashlib.file_digest(f,"sha256").digest()==hashlib.file_digest(g,"sha256").digest()
assert c["db_name"]==c["db_user"]==db and c["db_host"]=="127.0.0.1"
assert c["maintenance_mode"]==c["pause_scheduler"]==common["maintenance_mode"]==common["pause_scheduler"]==1
print("Verified regular site files:",count)
PY
echo "PASS: Separate site tree, file bytes, ownership, modes, archived key and attachment bytes"
# A new private volume, no published ports, no shared DB or sites mounts.
python3 - "$WORK/root-password" <<'PY'
import os,secrets,sys
with open(sys.argv[1],"x") as f:
    f.write(secrets.token_hex(32))
os.chmod(sys.argv[1],0o444)
PY
docker volume create --label "$LABEL" "$VOL" >/dev/null
docker run -d --pull=never --name "$CTR" --label "$LABEL" --network none --restart no \
  --mount "type=volume,src=$VOL,dst=/var/lib/mysql" \
  --mount "type=bind,src=$WORK/root-password,dst=/run/secrets/rollback-root,readonly" \
  -e MARIADB_ROOT_PASSWORD_FILE=/run/secrets/rollback-root "$IMAGE" --event-scheduler=OFF >"$WORK/container.id"
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$CTR")" = none
test "$(docker inspect --format '{{.Image}}' "$CTR")" = "$IMAGE"
test "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/mysql"}}{{.Name}}{{end}}{{end}}' "$CTR")" = "$VOL"
test "$(docker inspect --format '{{len .Mounts}}' "$CTR")" = 2
sql(){ docker exec "$CTR" sh -c 'export MYSQL_PWD="$(cat /run/secrets/rollback-root)"; exec mariadb --protocol=socket -uroot -Nse "$1" "$2"' sh "$1" "$DB"; }
admin(){ docker exec "$CTR" sh -c 'export MYSQL_PWD="$(cat /run/secrets/rollback-root)"; exec mariadb --protocol=socket -uroot -Nse "$1"' sh "$1"; }
ready=0
for _ in $(seq 1 90); do
    if docker exec "$CTR" healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1 && test "$(admin 'SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME="ccpc_restore_prod_20261202";' 2>/dev/null)" = "$(printf 'OFF\n0')"; then
        ready=1; break
    fi
    sleep 2
done
test "$ready" = 1
test "$(snapshot)" = "$before"
echo "PASS: Fresh isolated MariaDB, original schema absent, event scheduler disabled"
# Original checkpoint was made using mariadb-dump --databases. Restore only
# into the new standalone server, using its Unix socket and new root secret.
gzip -dc "$CHECK/database.sql.gz" | docker exec -i "$CTR" sh -c 'export MYSQL_PWD="$(cat /run/secrets/rollback-root)"; exec mariadb --protocol=socket -uroot' >"$WORK/import.log" 2>&1
echo "PASS: Native MariaDB import exited successfully"
baseline="$(sql 'START TRANSACTION READ ONLY; SELECT CONCAT_WS(",",(SELECT COUNT(*) FROM tabCompany),(SELECT COUNT(*) FROM tabItem),(SELECT COUNT(*) FROM tabWarehouse),(SELECT COUNT(*) FROM tabAccount),(SELECT COUNT(*) FROM tabDepartment),(SELECT COUNT(*) FROM `tabStock Entry`),(SELECT COUNT(*) FROM `tabStock Ledger Entry`),(SELECT COUNT(*) FROM `tabGL Entry`),(SELECT COUNT(*) FROM `tabPurchase Invoice`),(SELECT COUNT(*) FROM `tabSales Invoice`),(SELECT COUNT(*) FROM tabUser),(SELECT COUNT(*) FROM tabSupplier),(SELECT COUNT(*) FROM tabCustomer),(SELECT COUNT(*) FROM `tabCost Center`),(SELECT COUNT(*) FROM tabEmployee),(SELECT COUNT(*) FROM tabFile),(SELECT COUNT(*) FROM `__Auth` WHERE encrypted=1),(SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE="BASE TABLE"),(SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE())); ROLLBACK;')"
test "$baseline" = "$(cat "$CHECK/baseline.csv")"
echo "PASS: All 19 pre-migration baseline values match"
sql 'START TRANSACTION READ ONLY; SELECT file_url FROM tabFile WHERE is_private=1 AND is_folder=0; ROLLBACK;' >"$WORK/private-reference.txt" 2>"$WORK/reference.log"
python3 - "$WORK" "$SITE" >"$WORK/reference-audit.log" 2>&1 <<'PY'
import sys
from pathlib import Path
from urllib.parse import unquote
work=Path(sys.argv[1])
refs=(work/"private-reference.txt").read_text().splitlines()
assert len(refs)==1
ref=unquote(refs[0])
assert ref.startswith("/private/files/") and ".." not in Path(ref).parts
p=work/"sites"/sys.argv[2]/ref.lstrip("/")
assert p.is_file() and not p.is_symlink()
PY
test "$(snapshot)" = "$before"
(cd "$CHECK"; sha256sum -c SHA256SUMS >/dev/null)
test "$(ls /sys/class/net)" = lo
echo "PASS: Private File reference resolves; original checkpoint and recovery services unchanged"
echo "PASS: DISPOSABLE CHECKPOINT DATABASE AND SITE RESTORATION"
echo "HOLD: Restored site config is an archived copy; do not launch it against the existing guest DB."
echo "HOLD: Preserve disposable target; exact old application image, application login and live rollback remain untested."
