#!/usr/bin/env bash
# One-shot native restore in dedicated offline QEMU guest only.
set -Eeuo pipefail
umask 077
fail(){ echo "STOP: $*" >&2; exit 1; }
test "$(id -u)" = 0 && test "${SUDO_USER:-}" = ccpc-restore || fail "Use sudo in recovery guest"
test "$(cat /sys/class/dmi/id/product_serial)" = CCPC-PROD-REHEARSAL-20261202 || fail "Wrong guest"
test "$(ls /sys/class/net)" = lo || fail "Guest network not isolated"
test "$(docker info --format '{{.DockerRootDir}}')" = /var/lib/ccpc-recovery-docker
test "$(docker info --format '{{.Name}}')" = ccpc-recovery
IMAGE=sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3
test "$(docker image inspect --format '{{.Id}}' ccpcerp:phase1-8b05ebe-candidate)" = "$IMAGE"
test "$(docker image inspect --format '{{.Architecture}}/{{.Os}}' "$IMAGE")" = amd64/linux
test "$(docker run --rm --pull=never --network none --read-only --cap-drop ALL --entrypoint /usr/bin/id "$IMAGE" -u)" = 1000
DB=ccpc_restore_prod_20261202
SITE=ccpc-restore-prod-20261202.localhost
ROOT=/var/lib/ccpc-recovery-frappe-restore-prod-20261202
MEDIA=/mnt/ccpc-prod-rehearsal-media
test ! -e "$ROOT" && test ! -L "$ROOT" || fail "Recovery root already exists; do not repeat"
test "$(findmnt -n -o SOURCE --mountpoint "$MEDIA")" = /dev/vdc
case ",$(findmnt -n -o VFS-OPTIONS --mountpoint "$MEDIA")," in *,ro,*) ;; *) fail "Media not read-only";; esac
test "$(sha256sum "$MEDIA/production-backup.tar" | cut -d ' ' -f1)" = d36f638d2567999658386b36b5f37155e190095e9c8efc6de3abaf2c55628e35
docker exec ccpc-recovery-mariadb healthcheck.sh --connect --innodb_initialized
test "$(docker exec ccpc-recovery-redis-cache redis-cli -p 13000 PING)" = PONG
test "$(docker exec ccpc-recovery-redis-queue redis-cli -p 11000 PING)" = PONG
for port in 3306 13000 11000; do
  test "$(ss -lntH "sport = :$port" | awk '{print $4}')" = "127.0.0.1:$port"
done
absent(){
  result="$(docker exec ccpc-recovery-mariadb sh -c 'export MYSQL_PWD="$(cat /run/secrets/mariadb-root)"; exec mariadb -uroot -Nse "$1"' sh "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='$DB'; SELECT COUNT(*) FROM mysql.user WHERE User='$DB';")"
  test "$result" = "$(printf '0\n0')" || fail "Target schema/user already exists"
}
absent
echo "PASS: Exact isolated guest, image, media, services and unused target"
mkdir -m 700 "$ROOT"
python3 - "$ROOT" "$MEDIA/production-backup.tar" "$DB" "$SITE" <<'PY'
import base64, gzip, hashlib, json, os, re, secrets, sys, tarfile
from pathlib import Path
root, archive = map(Path, sys.argv[1:3])
db, site = sys.argv[3:]
prefix = "20261202_134715-ccpcerp_local"
names = {
    prefix+"-database.sql.gz": ("database.sql.gz",1199348),
    prefix+"-files.tar": ("public.tar",10240),
    prefix+"-private-files.tar": ("private.tar",20480),
    prefix+"-site_config_backup.json": (None,324),
}
for d in (root/"input",root/"sites",root/"logs",root/"sites"/site):
    d.mkdir(mode=0o700)
    os.chown(d,1000,1000)
with tarfile.open(archive,"r") as tf:
    members=tf.getmembers()
    assert len(members)==5 and all(m.isfile() for m in members)
    assert {m.name for m in members}==set(names)|{"SHA256SUMS"}
    receipt={}
    for line in tf.extractfile("SHA256SUMS").read().decode("ascii").splitlines():
        digest,name=line.split("  ",1)
        assert re.fullmatch("[0-9a-f]{64}",digest) and name in names and name not in receipt
        receipt[name]=digest
    assert set(receipt)==set(names)
    for name,(target,size) in names.items():
        data=tf.extractfile(name).read()
        assert len(data)==size and hashlib.sha256(data).hexdigest()==receipt[name]
        if target:
            p=root/"input"/target
            with p.open("xb") as f: f.write(data)
            os.chown(p,1000,1000)
        else:
            config=json.loads(data)
            key=config["encryption_key"]
            assert isinstance(key,str) and len(base64.urlsafe_b64decode(key))==32
    print("PASS: Four backup component hashes and archived key format (not printed)")
with gzip.open(root/"input/database.sql.gz","rb") as f:
    while f.read(1024*1024): pass
for filename,kind in (("public.tar","public"),("private.tar","private")):
    with tarfile.open(root/"input"/filename,"r") as tf:
        for m in tf.getmembers():
            parts=m.name.split("/")
            assert not m.name.startswith("/") and ".." not in parts and (m.isdir() or m.isfile()), "Unsafe attachment member"
            # Match the pinned native GNU tar --strip-components=2 layout.
            rel=parts[2:]
            assert len(rel)>=2 and rel[:2]==[kind,"files"], "Unexpected attachment archive layout"
            assert all(p not in ("",".","..") for p in rel), "Unsafe stripped attachment path"
common={"db_host":"127.0.0.1","db_port":3306,"redis_cache":"redis://127.0.0.1:13000","redis_queue":"redis://127.0.0.1:11000","redis_socketio":"redis://127.0.0.1:13000","pause_scheduler":1,"maintenance_mode":1}
siteconf={"db_name":db,"db_user":db,"db_password":secrets.token_hex(32),"db_type":"mariadb","db_host":"127.0.0.1","db_port":3306,"encryption_key":key,"pause_scheduler":1,"maintenance_mode":1}
for path,text in ((root/"sites/apps.txt","frappe\nerpnext\nccpcerp\n"),(root/"sites/common_site_config.json",json.dumps(common)),(root/"sites"/site/"site_config.json",json.dumps(siteconf))):
    with path.open("x") as f: f.write(text+"\n")
    os.chown(path,1000,1000)
print("PASS: Attachment paths validated and fresh recovery-only configuration staged")
PY
# Temporary root password is only in guest tmpfs; never in args or output.
AUTH="$(mktemp -d /run/ccpc-prod-restore-auth-XXXXXXXX)"
cleanup(){ rm -f -- "$AUTH/common_site_config.json"; rmdir -- "$AUTH"; }
trap cleanup EXIT
test "$(findmnt -n -o FSTYPE -T "$AUTH")" = tmpfs
python3 - "$ROOT" "$AUTH" <<'PY'
import json,os,sys
from pathlib import Path
root,auth=map(Path,sys.argv[1:])
c=json.loads((root/"sites/common_site_config.json").read_text())
c["mariadb_root_login"]="root"
c["mariadb_root_password"]=Path("/var/lib/ccpc-recovery-secrets/mariadb-root").read_text().strip()
assert c["mariadb_root_password"]
p=auth/"common_site_config.json"
with p.open("x") as f: json.dump(c,f)
os.chown(p,1000,1000)
PY
absent
test "$(ls /sys/class/net)" = lo
echo "PASS: Target rechecked absent; starting native restore (private log)"
# Restore itself performs standard Frappe initialization, not bench migrate.
BENCH=/home/frappe/frappe-bench
if docker run --rm --pull=never --network host --read-only --user 1000:1000 \
  --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,mode=1777 \
  -e FRAPPE_STREAM_LOGGING=1 \
  --mount "type=bind,src=$ROOT/sites,dst=$BENCH/sites" \
  --mount "type=bind,src=$ROOT/logs,dst=$BENCH/logs" \
  --mount "type=bind,src=$ROOT/input,dst=/mnt/ccpc-restore-input,readonly" \
  --mount "type=bind,src=$AUTH/common_site_config.json,dst=$BENCH/sites/common_site_config.json,readonly" \
  --entrypoint /bin/bash -w "$BENCH" "$IMAGE" -c \
  'exec bench --site ccpc-restore-prod-20261202.localhost restore /mnt/ccpc-restore-input/database.sql.gz --with-public-files /mnt/ccpc-restore-input/public.tar --with-private-files /mnt/ccpc-restore-input/private.tar' \
  </dev/null >"$ROOT/restore.log" 2>&1; then
  grep -Fq "Site $SITE has been restored with files" "$ROOT/restore.log" || fail "Native success banner missing; preserve private log"
  grep -Fq "Scheduler is disabled" "$ROOT/restore.log" || fail "Scheduler disabled marker missing; preserve private log"
else
  fail "Native restore returned nonzero. Preserve private restore.log; do NOT retry or paste raw log."
fi
python3 - "$ROOT" "$MEDIA/production-backup.tar" "$SITE" "$DB" <<'PY'
import json,sys,tarfile
from pathlib import Path
root,archive=map(Path,sys.argv[1:3])
site,db=sys.argv[3:]
c=json.loads((root/"sites"/site/"site_config.json").read_text())
with tarfile.open(archive) as tf:
    orig=json.load(tf.extractfile("20261202_134715-ccpcerp_local-site_config_backup.json"))
assert c["db_name"]==c["db_user"]==db and c["db_host"]=="127.0.0.1"
assert c["db_password"]!=orig.get("db_password")
assert c["encryption_key"]==orig["encryption_key"]
assert c["pause_scheduler"]==c["maintenance_mode"]==1
print("PASS: Recovery DB identity, original encryption key and safety settings preserved")
PY
echo "PASS: NATIVE ISOLATED PRODUCTION RESTORE COMPLETED"
echo "HOLD: Independent database/attachment/credential recovery audit; no bench migrate or deployment"
