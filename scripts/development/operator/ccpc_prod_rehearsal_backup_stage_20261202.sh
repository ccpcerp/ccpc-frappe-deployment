#!/usr/bin/env bash
# Run under sudo unshare --mount --propagation private on the approved production host.
# Read existing NAS backup only; no bench, Docker, database or service writes.
set -Eeuo pipefail
umask 077
export LC_ALL=C
fail(){ echo "STOP: $*" >&2; exit 1; }
test "$(hostname -s)" = ccpcerp-prod || fail "Wrong host"
test "$(id -u)" = 0 && test "${SUDO_USER:-}" = ccpcadmin || fail "Expected ccpcadmin sudo"
test "$(readlink /proc/self/ns/mnt)" != "$(readlink /proc/1/ns/mnt)" || fail "Private mount namespace required"
HOME_DIR="$(getent passwd ccpcadmin | cut -d: -f6)"
test "$HOME_DIR" = /home/ccpcadmin
MOUNT=/mnt/ccpcerp-prod_backups
CRED=/etc/ccpc-prod-nas/credentials
SHARE=//192.168.50.132/ccpcerp-prod_backups
RUN=ccpc-prod-predeploy-20261202_134715
test -d "$MOUNT" && test ! -L "$MOUNT"
test -f "$CRED" && test ! -L "$CRED"
test "$(stat -c '%u:%a' "$CRED")" = 0:600
test "$(stat -c '%u:%a' "$(dirname "$CRED")")" = 0:700
if mountpoint -q "$MOUNT"; then fail "Existing mount; do not touch"; fi
test "$(df -Pk "$HOME_DIR" | awk 'END {print $4}')" -ge 1048576
STAGE="$(mktemp -d "$HOME_DIR/.ccpc-prod-rehearsal-transfer-20261202-XXXXXXXX")"
echo "Private staging: $STAGE"
mounted=0
finish(){
  if [ "$mounted" = 1 ]; then
    if ! umount "$MOUNT"; then
      echo "STOP: private namespace unmount failed" >&2
      return 1
    fi
  fi
}
trap finish EXIT
mount -t cifs "$SHARE" "$MOUNT" -o "credentials=$CRED,vers=3.1.1,sec=ntlmssp,ro,nosuid,nodev,noexec"
mounted=1
test "$(findmnt -n -o SOURCE --mountpoint "$MOUNT")" = "$SHARE"
test "$(findmnt -n -o FSTYPE --mountpoint "$MOUNT")" = cifs
case ",$(findmnt -n -o VFS-OPTIONS --mountpoint "$MOUNT")," in *,ro,*) ;; *) fail "NAS is not read-only";; esac
echo "PASS: Dedicated NAS mounted read-only in private namespace"
python3 - "$MOUNT/$RUN" "$STAGE" <<'PY'
import hashlib, json, os, re, shutil, stat, sys, tarfile
from pathlib import Path
source, stage = map(Path, sys.argv[1:])
prefix = "20261202_134715-ccpcerp_local"
expected = {
    prefix + "-database.sql.gz": 1199348,
    prefix + "-files.tar": 10240,
    prefix + "-private-files.tar": 20480,
    prefix + "-site_config_backup.json": 324,
}
def regular(p):
    assert stat.S_ISREG(p.lstat().st_mode), "Expected regular file"
assert stat.S_ISDIR(source.lstat().st_mode)
for n in ("COMPLETE", "SHA256SUMS"):
    regular(source/n)
    assert 0 < (source/n).stat().st_size <= 65536
receipt = (source/"SHA256SUMS").read_bytes()
digests = {}
for line in receipt.decode("ascii").splitlines():
    m = re.fullmatch(r"([0-9a-f]{64}) [ *](?:\./)?([^/]+)", line)
    assert m, "Unexpected receipt format"
    d, name = m.groups()
    assert name in expected and name not in digests, "Unexpected receipt entry"
    digests[name] = d
assert set(digests) == set(expected), "Expected exactly four backup entries"
def sha(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1024*1024), b""):
            h.update(b)
    return h.hexdigest()
for n, size in expected.items():
    p = source/n
    regular(p)
    assert p.stat().st_size == size, "Unexpected backup size"
    assert sha(p) == digests[n], "NAS source checksum mismatch"
    with p.open("rb") as src, (stage/n).open("xb") as dst:
        shutil.copyfileobj(src,dst)
    assert sha(stage/n) == digests[n] == sha(p), "Copy/readback checksum mismatch"
    print("PASS: verified backup component", n)
assert (source/"SHA256SUMS").read_bytes() == receipt, "Source receipt changed"
config = json.loads((stage/(prefix+"-site_config_backup.json")).read_text())
assert isinstance(config.get("encryption_key"), str) and config["encryption_key"], "Archived encryption key missing"
print("PASS: Archived encryption key present (value not printed)")
(stage/"SHA256SUMS").write_text("".join(f"{digests[n]}  {n}\n" for n in expected),encoding="ascii")
archive = stage/"production-backup.tar"
with tarfile.open(archive,"x") as tf:
    for n in [*expected,"SHA256SUMS"]:
        tf.add(stage/n,arcname=n,recursive=False)
with tarfile.open(archive,"r") as tf:
    assert {m.name for m in tf.getmembers()} == {*expected,"SHA256SUMS"}
    for n in expected:
        assert hashlib.sha256(tf.extractfile(n).read()).hexdigest() == digests[n]
    assert tf.extractfile("SHA256SUMS").read() == (stage/"SHA256SUMS").read_bytes()
print("PASS: Transfer archive contains exactly four verified components and receipt")
PY
umount "$MOUNT"
mounted=0
echo "PASS: Dedicated NAS safely unmounted"
# Keep raw component copies root-only; release only verified archive to ccpcadmin.
TRANSFER="$STAGE/production-backup.tar"
chown ccpcadmin:ccpcadmin "$TRANSFER"
chmod 600 "$TRANSFER"
chown ccpcadmin:ccpcadmin "$STAGE"
chmod 700 "$STAGE"
echo "Transfer archive: $TRANSFER"
sha256sum "$TRANSFER"
echo "PASS: PRODUCTION NAS READBACK AND PRIVATE TRANSFER ARCHIVE VERIFIED"
echo "HOLD: NO DATABASE RESTORE OR PRODUCTION DEPLOYMENT"
