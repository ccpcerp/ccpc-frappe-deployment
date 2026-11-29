#!/usr/bin/env bash
# Owner-approved PR46 DEVELOPMENT-only source checkout. Run during idle window.
# No migration, database writes, core app update, build, restart or PRODUCTION.
# Existing Nov 28 backup predates cleanup: check artifacts only, not a current migration recovery point.
# Stop on error; no automatic retry/rollback. Do not use for post-migration recovery.
set -euo pipefail
umask 077
export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10'
APP='/home/gani/deployments/frappe_docker/development/frappe-bench/apps/ccpcerp'
CTR='frappe_docker_devcontainer-frappe-1'
WORK='/workspace/development/frappe-bench'
SITE='development.localhost'
OLD='afcc7b48ff8c664b0b0c781f89864995b9a59691'
TARGET='f84dbd57f171084ed689ad35b1b7f082916e77e8'
BRANCH='review/company-default-cost-centers-2026-11-28'
ORIGIN='git@github.com:ccpcerp/ccpcerp.git'
BACKUP="sites/$SITE/private/backups/20261128_164035-development_localhost"

stop() { echo "STOP: $*" >&2; exit 1; }
check_app() {
    local expected="$1"
    [[ "$(git -C "$APP" rev-parse --show-toplevel)" == "$APP" ]] || stop 'Wrong app root'
    [[ "$(git -C "$APP" remote get-url origin)" == "$ORIGIN" ]] || stop 'Unexpected origin'
    [[ "$(git -C "$APP" rev-parse HEAD)" == "$expected" ]] || stop 'Unexpected host commit'
    [[ -z "$(git -C "$APP" status --porcelain=v1 --untracked-files=all)" ]] || stop 'Dirty host checkout'
    if git -C "$APP" symbolic-ref -q HEAD >/dev/null 2>&1; then
        stop 'Expected detached host checkout'
    fi
    [[ "$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/ccpcerp rev-parse HEAD)" == "$expected" ]] ||
        stop 'Container commit mismatch'
    [[ -z "$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/ccpcerp status --porcelain=v1 --untracked-files=all)" ]] ||
        stop 'Dirty container checkout'
}
[[ "$(hostname -s)" == 'ccpcerpserver' ]] || stop 'Wrong host'
[[ "$(docker inspect "$CTR" --format '{{.State.Running}}')" == true ]] || stop 'DEVELOPMENT container unavailable'
check_app "$OLD"
docker exec -u frappe -w "$WORK" "$CTR" test -f "sites/$SITE/site_config.json"
[[ "$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/frappe rev-parse HEAD)" == '988e54f3c4c291e2077a83809663f123731abe76' ]] ||
    stop 'Frappe commit drift'
[[ "$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/erpnext rev-parse HEAD)" == '4048fb70e14d1843956fcdabb7c3cca75a1cbcdd' ]] ||
    stop 'ERPNext commit drift'

# Inspect existing backup only; no config contents printed.
docker exec -u frappe -w "$WORK" "$CTR" bash -c '
    set -euo pipefail
    base="$1"
    for suffix in database.sql.gz files.tar private-files.tar site_config_backup.json; do
        test -f "$base-$suffix" && test ! -L "$base-$suffix" && test -s "$base-$suffix" || exit 1
    done
    gzip -t "$base-database.sql.gz"
    tar -tf "$base-files.tar" >/dev/null
    tar -tf "$base-private-files.tar" >/dev/null
    env/bin/python -c "import json,sys; assert isinstance(json.load(open(sys.argv[1])),dict)" "$base-site_config_backup.json"
' _ "$BACKUP" || stop 'Existing recovery artifacts missing or invalid'
echo 'PASS: Existing Nov 28 backup archives readable; restore not tested'

remote_head="$(git -C "$APP" ls-remote "$ORIGIN" "refs/heads/$BRANCH" | awk 'NR==1 {print $1}')"
[[ "$remote_head" == "$TARGET" ]] || stop 'Reviewed branch moved'
git -C "$APP" -c core.hooksPath=/dev/null fetch --no-tags "$ORIGIN" "refs/heads/$BRANCH"
[[ "$(git -C "$APP" rev-parse FETCH_HEAD)" == "$TARGET" ]] || stop 'Fetched commit mismatch'
git -C "$APP" merge-base --is-ancestor "$OLD" "$TARGET" || stop 'Unexpected ancestry'
check_app "$OLD"
git -C "$APP" -c core.hooksPath=/dev/null switch --detach "$TARGET"
check_app "$TARGET"
echo "PASS: DEVELOPMENT SOURCE-ONLY PR46 checkout at $TARGET"
echo 'NOT RUN: migrate, build, restart, core app updates, business writes or PRODUCTION.'
echo 'HOLD: no Withdrawal Slip issuance until migration and acceptance; fresh recovery point required before migration.'
