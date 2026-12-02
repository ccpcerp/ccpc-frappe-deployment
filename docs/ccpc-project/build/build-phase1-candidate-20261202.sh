#!/usr/bin/env bash
# Owner-approved one-shot candidate build only. Never deploys or uses live volumes.
set -Eeuo pipefail
umask 077
export LC_ALL=C
export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
unset SSH_AUTH_SOCK GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS
fail() { echo "STOP: $*" >&2; exit 1; }
test "$(hostname -s)" = ccpcerpserver || fail "Wrong host"
test "$(id -u)" -ne 0 || fail "Run as the existing DEVELOPMENT operator, not root"
test "$(uname -m)" = x86_64 || fail "Wrong architecture"
test -z "${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${BUILDX_BUILDER:-}" || fail "Non-default Docker selection"
test "$(docker context show)" = default
test "$(docker context inspect default --format '{{.Endpoints.docker.Host}}')" = unix:///var/run/docker.sock
test "$(docker info --format '{{.OSType}}/{{.Architecture}}')" = linux/x86_64
awk '/MemAvailable:/ {exit !($2 >= 16*1024*1024)}' /proc/meminfo || fail "Less than 16 GiB available RAM"
test "$(df -Pk "$HOME" | awk 'END {print $4}')" -ge 62914560 || fail "Less than 60 GiB workspace free"
test "$(df -Pk / | awk 'END {print $4}')" -ge 62914560 || fail "Less than 60 GiB root free"

TAG=ccpcerp:phase1-8b05ebe-candidate
DEV=frappe_docker_devcontainer-frappe-1
DEV_STATE="$(docker inspect --format '{{.Id}}|{{.Image}}|{{.State.StartedAt}}|{{.State.Running}}' "$DEV")"
case "$DEV_STATE" in *'|true') ;; *) fail "DEVELOPMENT container not running";; esac
if docker image inspect "$TAG" >/dev/null 2>&1; then fail "Candidate tag already exists"; fi

FRAPPE=988e54f3c4c291e2077a83809663f123731abe76
ERP=4048fb70e14d1843956fcdabb7c3cca75a1cbcdd
CCPC=8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2
PATCH=b543d14453d4370c6ddaf53bee8f8b786bf9199d5ce33182eb80aa5080e85ba1
OVERLAY=13bfff41433c9ac380b9ed632911674b9b87f7e7cb728388912ed50c79c63d0e
CONTEXT=fd751ab7c39c252e469e1d59d6ebbb1408381061
RECIPE=5a92d938addc8db127eb59585b06cb73d3a2c3f0
RECIPE_BLOB=c5fc82610a063050f15922f4e20b5548069d992b
WORK="$(mktemp -d "$HOME/.ccpc-phase1-build-20261202-XXXXXXXX")"
echo "Build workspace: $WORK"
trap 'echo "STOP: build or verification failed; preserve workspace and diagnostic log: $WORK" >&2' ERR
mkdir "$WORK/context" "$WORK/context/source-repos"
cd "$WORK"

echo "=== PINNED BUILD INPUTS ==="
git init -q --bare recipe.git
git -C recipe.git -c credential.helper= fetch --no-tags --depth=1 https://github.com/ccpcerp/ccpc-frappe-deployment.git "$CONTEXT"
test "$(git -C recipe.git rev-parse FETCH_HEAD^{commit})" = "$CONTEXT"
git -C recipe.git archive "$CONTEXT" \
  resources/core/nginx/nginx-template.conf \
  resources/core/nginx/nginx-entrypoint.sh \
  resources/core/nginx/security_headers.conf \
  resources/core/main-entrypoint.sh \
  resources/core/start.sh \
  resources/patches/erpnext-v16.34.2-ccpc.patch |
  tar -xf - -C context
git -C recipe.git -c credential.helper= fetch --no-tags --depth=1 https://github.com/ccpcerp/ccpc-frappe-deployment.git "$RECIPE"
test "$(git -C recipe.git rev-parse FETCH_HEAD^{commit})" = "$RECIPE"
git -C recipe.git show "$RECIPE:docs/ccpc-project/build/Containerfile.phase1-20261202" > context/Containerfile
test "$(git hash-object context/Containerfile)" = "$RECIPE_BLOB"
test "$(sha256sum context/resources/patches/erpnext-v16.34.2-ccpc.patch | awk '{print $1}')" = "$PATCH"

stage_source() {
  local name="$1" url="$2" ref="$3" expected="$4" dst="context/source-repos/$1"
  git init -q --bare "$dst"
  git -C "$dst" -c credential.helper= fetch --no-tags --depth=1 "$url" "$ref"
  test "$(git -C "$dst" rev-parse FETCH_HEAD^{commit})" = "$expected"
  git -C "$dst" update-ref refs/heads/ccpc-pinned "$expected"
  git -C "$dst" symbolic-ref HEAD refs/heads/ccpc-pinned
  test "$(git -C "$dst" rev-parse HEAD)" = "$expected"
  echo "PASS: $name $expected"
}
stage_source frappe https://github.com/frappe/frappe.git refs/tags/v16.33.1 "$FRAPPE"
stage_source erpnext https://github.com/frappe/erpnext.git refs/tags/v16.34.2 "$ERP"
stage_source ccpcerp https://github.com/ccpcerp/ccpcerp.git refs/heads/release/withdrawal-department-phase1-2026-11-17 "$CCPC"

cat > context/candidate-apps.json <<'JSON'
[
  {"url":"file:///opt/ccpc-sources/erpnext","branch":"ccpc-pinned"},
  {"url":"file:///opt/ccpc-sources/ccpcerp","branch":"ccpc-pinned"}
]
JSON

echo "=== PYTHON BASE IMAGE ==="
docker buildx imagetools inspect --raw docker.io/library/python:3.14.2-slim-bookworm > base-index.json
BASE_DIGEST="$(python3 - <<'PY'
import json, re
with open("base-index.json") as f:
    index = json.load(f)
digests = [m["digest"] for m in index["manifests"]
           if m.get("platform", {}).get("os") == "linux"
           and m.get("platform", {}).get("architecture") == "amd64"
           and m.get("platform", {}).get("variant", "") in ("", "v1")]
assert len(digests) == 1 and re.fullmatch(r"sha256:[0-9a-f]{64}", digests[0])
print(digests[0])
PY
)"
BASE="docker.io/library/python@$BASE_DIGEST"
echo "BASE_IMAGE=$BASE"
printf '%s\n' "$BASE" > base-image.txt
test "$(docker inspect --format '{{.Id}}|{{.Image}}|{{.State.StartedAt}}|{{.State.Running}}' "$DEV")" = "$DEV_STATE"
if docker image inspect "$TAG" >/dev/null 2>&1; then fail "Candidate tag now exists"; fi

echo "=== BUILD CANDIDATE (source only; no live volumes or SSH) ==="
echo "Private build log: $WORK/build.log"
docker buildx build --builder default --platform linux/amd64 --load \
  --progress plain --no-cache \
  --build-arg BASE_IMAGE="$BASE" \
  --build-arg BENCH_VERSION=5.31.0 \
  --build-arg YARN_VERSION=1.22.22 \
  --build-arg NODE_VERSION=24.13.0 \
  --build-arg EXPECTED_FRAPPE_SHA="$FRAPPE" \
  --build-arg EXPECTED_ERPNEXT_SHA="$ERP" \
  --build-arg EXPECTED_CCPC_SHA="$CCPC" \
  --build-arg EXPECTED_ERPNEXT_PATCH_SHA="$PATCH" \
  --build-arg EXPECTED_ERPNEXT_OVERLAY_STATE_SHA="$OVERLAY" \
  --tag "$TAG" --file context/Containerfile context > build.log 2>&1

IMAGE="$(docker image inspect --format '{{.Id}}' "$TAG")"
echo "Candidate image ID: $IMAGE"
test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$IMAGE")" = linux/amd64
check_label() {
  test "$(docker image inspect --format "{{index .Config.Labels \"$1\"}}" "$IMAGE")" = "$2"
}
check_label org.ccpc.frappe.sha "$FRAPPE"
check_label org.ccpc.erpnext.sha "$ERP"
check_label org.ccpc.ccpcerp.sha "$CCPC"
check_label org.ccpc.erpnext.patch.sha256 "$PATCH"
check_label org.ccpc.erpnext.overlay.sha256 "$OVERLAY"
echo "PASS: Five candidate provenance labels"

echo "=== ISOLATED IMAGE SMOKE CHECK ==="
docker run --rm -i --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --entrypoint /bin/bash "$IMAGE" -s <<'BASH'
set -euo pipefail
cd /home/frappe/frappe-bench
test "$(env/bin/python --version)" = "Python 3.14.2"
test "$(bench --version)" = "5.31.0"
test "$(node --version)" = "v24.13.0"
test "$(yarn --version)" = "1.22.22"
check_blob() {
  test "$(git hash-object "$1")" = "$2"
  echo "PASS: $1"
}
check_blob apps/ccpcerp/ccpcerp/hooks.py 015ff1707ed2a2aa319e3f086e5b67b424ded4b3
check_blob apps/ccpcerp/ccpcerp/patches.txt 42cd0635e2d6ccb5464f98de6377105e9c93bf1d
check_blob apps/ccpcerp/ccpcerp/ccpc_erp/withdrawal_slip_stock.py ba79f9a44918d35084499faf99f88874e79c6ec2
check_blob apps/ccpcerp/ccpcerp/ccpc_erp/bc_issue_runtime.py b22a0f3c649a2ea8afc23367e98ab9519f8c0007
check_blob apps/ccpcerp/ccpcerp/ccpc_erp/bc_issue_allocation.py e8b20ce8e00b087c7166daed4958d8ce714487e5
check_blob apps/ccpcerp/ccpcerp/ccpc_erp/report/ccpc_department_material_consumption/ccpc_department_material_consumption.py a857786ef976fde4be611f1bf03c1c62c4951075
check_blob apps/frappe/frappe/commands/site.py 4b648dbae8afc3757419120c76455a9c4fee7e5d
check_blob apps/frappe/frappe/utils/backups.py 5967c74ee69c403d8a1373dec5c66760df10faee
(
 cd apps/erpnext
 actual="$(sha256sum banking/yarn.lock erpnext/stock/doctype/item/item.json erpnext/stock/doctype/item/item.py | sha256sum | awk '{print $1}')"
 test "$actual" = 13bfff41433c9ac380b9ed632911674b9b87f7e7cb728388912ed50c79c63d0e
)
test -s assets/assets.json
test -d assets/frappe
test -d assets/erpnext
test -d assets/ccpcerp
env/bin/python - <<'PY'
import json
from pathlib import Path
p = Path("assets/assets.json")
assert isinstance(json.loads(p.read_text()), dict) and json.loads(p.read_text())
print("PASS: Nonempty compiled asset manifest")
PY
echo "PASS: Toolchain, source sample, overlay and asset smoke checks"
BASH

test "$(docker inspect --format '{{.Id}}|{{.Image}}|{{.State.StartedAt}}|{{.State.Running}}' "$DEV")" = "$DEV_STATE"
test "$(docker image inspect --format '{{.Id}}' "$TAG")" = "$IMAGE"
printf '%s\n' "$IMAGE" > candidate-image-id.txt
echo "PASS: DEVELOPMENT container identity/start time unchanged"
echo "PASS: PRODUCTION CANDIDATE IMAGE BUILT AND SMOKE VERIFIED"
echo "HOLD: ISOLATED PRODUCTION RESTORE/MIGRATION AND DEPLOYMENT APPROVAL"
