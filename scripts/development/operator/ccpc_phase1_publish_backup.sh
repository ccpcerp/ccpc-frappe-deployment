#!/usr/bin/env bash
# Publish only the seven verified checkpoint components; never copy logs or secrets
# outside the authorized backup set. No Docker/service/database changes.
# Execute under sudo unshare --mount --propagation private after separate approval.
set -Eeuo pipefail
umask 077
export LC_ALL=C
fail(){ echo "STOP: $*; preserve existing files, do not retry blindly" >&2; exit 1; }
if [[ "${1:-}" == self-test ]]; then
    echo "PASS: Script parsed; no mount or publication operations"
    exit 0
fi
[[ "$#" == 1 && "$1" == CONSISTENT-BACKUP-NAS-ONLY ]] || fail "Separate publication approval required"
[[ "$(hostname -s)" == ccpcerp-prod && "$(id -u)" == 0 && "${SUDO_USER:-}" == ccpcadmin ]] || fail "Wrong host/operator"
[[ "$(readlink /proc/self/ns/mnt)" != "$(readlink /proc/1/ns/mnt)" ]] || fail "Private mount namespace required"
RUN=/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f
WORK="$RUN/fresh-backup"
MOUNT=/mnt/ccpcerp-prod_backups
CRED=/etc/ccpc-prod-nas/credentials
SHARE=//192.168.50.132/ccpcerp-prod_backups
NAME=ccpc-prod-phase1-20261203-1d8bed4df5d4e30f
[[ -d "$WORK" && ! -L "$WORK" && "$(stat -c '%u:%a' "$WORK")" == 0:700 ]] || fail "Invalid private checkpoint"
[[ -f "$WORK/LOCAL_CAPTURE_PASS" && ! -L "$WORK/LOCAL_CAPTURE_PASS" ]] || fail "Local capture not verified"
[[ ! -e "$WORK/NAS_READBACK_PASS" ]] || fail "Receipt already exists"
[[ -d "$MOUNT" && ! -L "$MOUNT" && -f "$CRED" && ! -L "$CRED" ]] || fail "Invalid NAS paths"
[[ "$(stat -c '%u:%a' "$CRED")" == 0:600 && "$(stat -c '%u:%a' "$(dirname "$CRED")")" == 0:700 ]] || fail "Invalid NAS credential permissions"
mountpoint -q "$MOUNT" && fail "Existing mount; do not touch"
for unit in ccpc-erpnext-upstream.socket ccpc-erpnext-upstream.service; do
    [[ "$(systemctl show -p ActiveState --value "$unit")" == inactive ]] || fail "Ingress not held"
done
verify() {
    python3 - "$WORK" "$1" "$2" <<'PY'
import hashlib, os, re, shutil, stat, sys
from pathlib import Path
src, dest, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
expected = {
    "sites.tar", "database.sql", "baseline.csv", "native/database.sql.gz",
    "native/files.tar", "native/private-files.tar", "native/site_config_backup.json",
}
def regular(p):
    assert stat.S_ISREG(p.lstat().st_mode), "Expected regular file"
def sha(p):
    regular(p)
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1024*1024), b""):
            h.update(b)
    return h.hexdigest()
regular(src/"SHA256SUMS")
receipt = (src/"SHA256SUMS").read_bytes()
entries = {}
for line in receipt.decode("ascii").splitlines():
    m = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
    assert m, "Invalid manifest line"
    digest, name = m.groups()
    assert name in expected and name not in entries, "Unexpected manifest member"
    entries[name] = digest
assert set(entries) == expected, "Incomplete manifest"
assert stat.S_ISDIR((src/"native").lstat().st_mode)
for name, digest in entries.items():
    assert sha(src/name) == digest, "Local checksum mismatch"
if mode == "copy":
    dest.mkdir(mode=0o700)  # exclusive; no overwrite of any prior attempt
    (dest/"native").mkdir(mode=0o700)
    for name in sorted(entries):
        with (src/name).open("rb") as a, (dest/name).open("xb") as b:
            shutil.copyfileobj(a, b)
            b.flush()
            os.fsync(b.fileno())
    with (dest/"SHA256SUMS").open("xb") as f:
        f.write(receipt)
        f.flush()
        os.fsync(f.fileno())
assert stat.S_ISDIR(dest.lstat().st_mode) and stat.S_ISDIR((dest/"native").lstat().st_mode)
assert (dest/"SHA256SUMS").read_bytes() == receipt
for name, digest in entries.items():
    assert sha(dest/name) == digest == sha(src/name), "NAS checksum mismatch"
assert (src/"SHA256SUMS").read_bytes() == receipt
if mode == "copy":
    with (dest/"COMPLETE").open("xb") as f:
        f.write(b"Seven checkpoint components copied and verified; independent readback required.\n")
        f.flush()
        os.fsync(f.fileno())
else:
    regular(dest/"COMPLETE")
    assert (dest/"COMPLETE").read_bytes() == b"Seven checkpoint components copied and verified; independent readback required.\n"
assert {p.name for p in dest.iterdir()} == {"sites.tar","database.sql","baseline.csv","native","SHA256SUMS","COMPLETE"}
assert {p.name for p in (dest/"native").iterdir()} == {Path(n).name for n in expected if n.startswith("native/")}
print("PASS: Seven exact checkpoint components and manifest verified", mode)
PY
}
mounted=0
finish(){ if [[ "$mounted" == 1 ]]; then umount "$MOUNT" || echo "STOP: private unmount failed" >&2; fi; }
trap finish EXIT
mount_nas(){
    mount -t cifs "$SHARE" "$MOUNT" -o "credentials=$CRED,vers=3.1.1,sec=ntlmssp,$1,nosuid,nodev,noexec,dir_mode=0700,file_mode=0600"
    mounted=1
    [[ "$(findmnt -n -o SOURCE --mountpoint "$MOUNT")" == "$SHARE" && "$(findmnt -n -o FSTYPE --mountpoint "$MOUNT")" == cifs ]] || fail "Unexpected NAS mount"
    case ",$(findmnt -n -o VFS-OPTIONS --mountpoint "$MOUNT")," in *,"$1",*) ;; *) fail "Unexpected mount access mode";; esac
}
mount_nas rw
verify "$MOUNT/$NAME" copy
sync -f "$MOUNT"
umount "$MOUNT"
mounted=0
mount_nas ro
verify "$MOUNT/$NAME" readback
umount "$MOUNT"
mounted=0
( set -o noclobber; printf '%s\n' "$NAME" > "$WORK/NAS_READBACK_PASS" )
echo "PASS: Independent read-only NAS receipt for seven checkpoint components"
echo "HOLD: Ingress remains closed; no restore or migration"
