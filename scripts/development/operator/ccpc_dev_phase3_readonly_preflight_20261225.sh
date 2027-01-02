#!/usr/bin/env bash
# Read-only DEVELOPMENT inventory. Not a deployment or a migration.
# Historical host/container names must be reconfirmed by operator.
set -euo pipefail
export GIT_OPTIONAL_LOCKS=0
export GIT_TERMINAL_PROMPT=0
CTR='frappe_docker_devcontainer-frappe-1'
WORK='/workspace/development/frappe-bench'
APP='/home/gani/deployments/frappe_docker/development/frappe-bench/apps/ccpcerp'
TARGET='cf03e734be2b307249a0a15bd85a088f3d7b9777'
stop(){ printf 'STOP: %s\n' "$*" >&2; exit 1; }
[[ "$(hostname -s)" == ccpcerpserver ]] || stop 'Historical DEVELOPMENT host identity differs'
[[ "$(docker inspect --format '{{.State.Running}}' "$CTR")" == true ]] || stop 'DEVELOPMENT container not running'
[[ "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$CTR")" == frappe_docker_devcontainer ]] || stop 'Compose project differs'
[[ "$(git -C "$APP" rev-parse --show-toplevel)" == "$APP" ]] || stop 'Unexpected host app root'
origin="$(git -C "$APP" remote get-url origin)"
case "$origin" in git@github.com:ccpcerp/ccpcerp.git|https://github.com/ccpcerp/ccpcerp.git) ;; *) stop 'Unexpected application origin (not printed)';; esac
host_head="$(git -C "$APP" rev-parse HEAD)"
printf 'HOST_APP_HEAD=%s\nCANDIDATE=%s\n' "$host_head" "$TARGET"
printf 'HOST_APP_BRANCH=%s\n' "$(git -C "$APP" branch --show-current)"
if [[ -n "$(git -C "$APP" status --porcelain=v1 --untracked-files=all)" ]]; then
    printf 'HOST_APP_DIRTY=yes (preserve all work)\n'
else
    printf 'HOST_APP_DIRTY=no\n'
fi
docker inspect --format 'DEV_CONTAINER_IMAGE={{.Image}} DEV_CONTAINER_ID={{.Id}}' "$CTR"
docker exec -i -u frappe -w "$WORK" "$CTR" bash -s -- "$host_head" <<'INNER'
set -euo pipefail
export GIT_OPTIONAL_LOCKS=0
expected="$1"
test "$(git -C apps/ccpcerp rev-parse HEAD)" = "$expected"
for app in frappe erpnext ccpcerp; do
    printf 'APP=%s HEAD=%s BRANCH=%s\n' "$app" "$(git -C "apps/$app" rev-parse HEAD)" "$(git -C "apps/$app" branch --show-current)"
    if [[ -n "$(git -C "apps/$app" status --porcelain=v1 --untracked-files=all)" ]]; then
        printf 'APP_DIRTY=%s yes\n' "$app"
    else
        printf 'APP_DIRTY=%s no\n' "$app"
    fi
done
# Only the known approved overlay paths; no diff contents or secrets.
for rel in banking/yarn.lock erpnext/stock/doctype/item/item.json erpnext/stock/doctype/item/item.py; do
    test -f "apps/erpnext/$rel" && sha256sum "apps/erpnext/$rel"
done
env/bin/python -I -B - <<'PY'
import json
from pathlib import Path
sites=Path("sites")
common=sites/"common_site_config.json"
assert common.is_file() and not common.is_symlink()
c=json.loads(common.read_text())
identities=[]
for p in sorted(sites.iterdir()):
    cfg=p/"site_config.json"
    if not cfg.is_file():
        continue
    assert not p.is_symlink() and not cfg.is_symlink()
    s=json.loads(cfg.read_text())
    effective={**c,**s}
    db=effective.get("db_name")
    assert isinstance(db,str) and db
    identities.append((effective.get("db_host"),effective.get("db_port",3306),db))
    print("SITE",p.name,"maintenance",int(bool(effective.get("maintenance_mode"))),
          "scheduler_paused",int(bool(effective.get("pause_scheduler"))),
          "scheduler_disabled",int(bool(effective.get("disable_scheduler"))),
          "encryption_key_present",int(bool(effective.get("encryption_key"))))
print("SITE_COUNT",len(identities),"DISTINCT_CONFIGURED_DATABASE_TARGETS",len(set(identities)))
assert identities
PY
printf 'READ_ONLY_CONTAINER_INVENTORY_COMPLETE\n'
INNER
printf 'READ_ONLY_INVENTORY_COMPLETE — no checkout, fetch, backup, database connection, restart or migration performed.\n'
printf 'HOLD: review source, site topology, runtime and fresh recovery point before any change.\n'
