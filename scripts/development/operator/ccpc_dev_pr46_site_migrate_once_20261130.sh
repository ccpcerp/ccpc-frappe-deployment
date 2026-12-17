#!/usr/bin/env bash
# Approved one-time DEVELOPMENT PR46 migration. No PRODUCTION or explicit service restart.
set -euo pipefail
umask 077
HOST=ccpcerpserver
CTR=frappe_docker_devcontainer-frappe-1
WORK=/workspace/development/frappe-bench
APP=/home/gani/deployments/frappe_docker/development/frappe-bench/apps/ccpcerp
SITE=development.localhost
TARGET=f84dbd57f171084ed689ad35b1b7f082916e77e8
NAS=/mnt/erpnext_backups
DEST="$NAS/ccpc-dev-pre-pr46-20261130_005147"
SRC="$WORK/sites/$SITE/private/backups"
BASE=20261130_005147-development_localhost
MARKER="$HOME/ccpc-reviewed-scripts/pr46-migrate-f84dbd5.attempted"
stop() { echo "STOP: $*" >&2; exit 1; }
trap 'echo "STOP: command failed at line $LINENO; inspect state, no automatic retry or restore." >&2' ERR
check_source() {
    [[ "$(hostname -s)" == "$HOST" ]] || stop 'Wrong host'
    [[ "$(git -C "$APP" rev-parse --show-toplevel)" == "$APP" ]] || stop 'Wrong app root'
    [[ "$(git -C "$APP" remote get-url origin)" == 'git@github.com:ccpcerp/ccpcerp.git' ]] || stop 'Wrong origin'
    [[ "$(git -C "$APP" rev-parse HEAD)" == "$TARGET" ]] || stop 'Wrong host app commit'
    [[ -z "$(git -C "$APP" status --porcelain=v1 --untracked-files=all)" ]] || stop 'Host app dirty'
    if git -C "$APP" symbolic-ref -q HEAD >/dev/null 2>&1; then stop 'Expected detached HEAD'; fi
    [[ "$(docker inspect "$CTR" --format '{{.State.Running}}')" == true ]] || stop 'Wrong container state'
    [[ "$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/ccpcerp rev-parse HEAD)" == "$TARGET" ]] || stop 'Container app commit mismatch'
    [[ -z "$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/ccpcerp status --porcelain=v1 --untracked-files=all)" ]] || stop 'Container app dirty'
    docker exec -u frappe -w "$WORK" "$CTR" test -f "sites/$SITE/site_config.json"
    [[ "$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/frappe rev-parse HEAD)" == '988e54f3c4c291e2077a83809663f123731abe76' ]] || stop 'Frappe pin changed'
    [[ "$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/erpnext rev-parse HEAD)" == '4048fb70e14d1843956fcdabb7c3cca75a1cbcdd' ]] || stop 'ERPNext pin changed'
    [[ -z "$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/frappe status --porcelain=v1 --untracked-files=all)" ]] || stop 'Frappe dirty'
    erpnext_status="$(docker exec -u frappe -w "$WORK" "$CTR" git -C apps/erpnext status --porcelain=v1 --untracked-files=all)"
    [[ "$erpnext_status" == $' M banking/yarn.lock\n M erpnext/stock/doctype/item/item.json\n M erpnext/stock/doctype/item/item.py' ]] || stop 'ERPNext modification list drift'
}
[[ ! -e "$MARKER" && ! -L "$MARKER" ]] || stop 'Migration already attempted'
check_source
echo 'PASS: exact PR46 and unchanged core app pins/status'
echo 'Confirm DEVELOPMENT is idle, no active users or pending writes, and no relevant data changes since 00:51 backup.'
read -r -p 'Type IDLE to proceed, anything else to stop: ' confirmation
[[ "$confirmation" == IDLE ]] || stop 'Idle window and recovery point not confirmed'
[[ "$(findmnt -rn -M "$NAS" -o SOURCE)" == '//192.168.50.132/erpnext_backups' ]] || stop 'NAS source mismatch'
[[ "$(findmnt -rn -M "$NAS" -o FSTYPE)" == cifs ]] || stop 'NAS not CIFS'
[[ -d "$DEST" && ! -L "$DEST" ]] || stop 'Recovery directory missing'
for suffix in database.sql.gz files.tar private-files.tar site_config_backup.json; do
    file="$BASE-$suffix"
    [[ -f "$DEST/$file" && ! -L "$DEST/$file" && -s "$DEST/$file" ]] || stop 'NAS backup component invalid'
    docker exec -u frappe "$CTR" bash -c 'test -f "$1" && test ! -L "$1" && test -s "$1"' _ "$SRC/$file"
    source_hash="$(docker exec -u frappe "$CTR" sha256sum "$SRC/$file")"
    dest_hash="$(sha256sum "$DEST/$file")"
    [[ "${source_hash%% *}" == "${dest_hash%% *}" ]] || stop 'Backup hash mismatch'
done
gzip -t "$DEST/$BASE-database.sql.gz"
tar -tf "$DEST/$BASE-files.tar" >/dev/null
tar -tf "$DEST/$BASE-private-files.tar" >/dev/null
python3 -m json.tool "$DEST/$BASE-site_config_backup.json" >/dev/null
echo 'PASS: NAS backup archives and 4/4 SHA256 verified'

# Sampled read-only preflight; does not prove total site inactivity.
audit="$(docker exec -i -u frappe -w "$WORK" "$CTR" bench --site "$SITE" mariadb --batch --raw <<'SQL'
START TRANSACTION READ ONLY;
SELECT CASE WHEN
 (SELECT COUNT(*) FROM `tabDocType` WHERE name IN (
 'CCPC Expense Mapping Scope','CCPC Expense Mapping Revision','CCPC Center Mapping Scope',
 'CCPC Center Mapping Revision','CCPC Accounting Mapping Decision','CCPC Mapping Decision Use',
 'CCPC Mapping Rejection Event','CCPC Mapping Retirement Request','CCPC Mapping Retirement Event'))=9
 AND (SELECT COUNT(*) FROM `tabDocPerm` WHERE parent IN (
 'CCPC Expense Mapping Scope','CCPC Expense Mapping Revision','CCPC Center Mapping Scope',
 'CCPC Center Mapping Revision','CCPC Accounting Mapping Decision','CCPC Mapping Decision Use',
 'CCPC Mapping Rejection Event','CCPC Mapping Retirement Request','CCPC Mapping Retirement Event'))=0
 AND (SELECT COUNT(*) FROM `tabCustom DocPerm` WHERE parent IN (
 'CCPC Expense Mapping Scope','CCPC Expense Mapping Revision','CCPC Center Mapping Scope',
 'CCPC Center Mapping Revision','CCPC Accounting Mapping Decision','CCPC Mapping Decision Use',
 'CCPC Mapping Rejection Event','CCPC Mapping Retirement Request','CCPC Mapping Retirement Event'))=0
 AND (SELECT COUNT(*) FROM `tabCompany` c JOIN `tabCost Center` cc ON cc.name=c.cost_center AND cc.company=c.name
 WHERE cc.is_group=0 AND cc.disabled=0 AND (
 (c.name='Cagayan Corn Products Corporation' AND cc.name='Main - CCPC')
 OR (c.name='Ricor Mills Corporation' AND cc.name='Main - RMC')))=2
 AND (SELECT COUNT(*) FROM `tabCCPC Center Mapping Revision` r JOIN `tabCCPC Center Mapping Scope` s
 ON s.name=r.mapping_scope WHERE r.name='srq204k4v9' AND r.approval_state='Approved'
 AND r.cost_center='Main - CCPC' AND s.company='Cagayan Corn Products Corporation'
 AND s.beneficiary_department='Wet Mill Plant - CCPC')=1
 AND (SELECT COUNT(*) FROM `tabCompany` WHERE name='_Test Company')=0
 AND (SELECT COUNT(*) FROM `tabStock Entry` WHERE docstatus=0 AND IFNULL(withdrawal_slip,'')!='')=0
 AND (SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()
 AND TABLE_NAME='tabStock Entry Detail' AND COLUMN_NAME='ccpc_center_assignment_source')=0
 AND (SELECT COUNT(*) FROM `tabUser` WHERE name='stockroom@personnel1.com' AND enabled=1)=1
 AND (SELECT COUNT(*) FROM `tabHas Role` WHERE parenttype='User' AND parent='stockroom@personnel1.com'
 AND role IN ('Stockroom Personnel','CCPC Mapping Preparer'))=2
 AND (SELECT COUNT(*) FROM `tabHas Role` WHERE parenttype='User' AND parent='stockroom@personnel1.com'
 AND role IN ('CCPC Accounting Mapping Approver','System Manager'))=0
 AND (SELECT COUNT(*) FROM `tabUser Permission` WHERE user='stockroom@personnel1.com' AND allow='Company')=1
 AND (SELECT COUNT(*) FROM `tabUser Permission` WHERE user='stockroom@personnel1.com' AND allow='Company'
 AND for_value='Cagayan Corn Products Corporation' AND apply_to_all_doctypes=1 AND IFNULL(applicable_for,'')=''
 AND is_default=0 AND hide_descendants=1)=1
 AND (SELECT COUNT(*) FROM `tabStock Entry` WHERE modified >= '2026-11-30 00:51:47')=0
 AND (SELECT COUNT(*) FROM `tabWithdrawal Slip` WHERE modified >= '2026-11-30 00:51:47')=0
 AND (SELECT COUNT(*) FROM `tabGL Entry` WHERE modified >= '2026-11-30 00:51:47')=0
 AND (SELECT COUNT(*) FROM `tabStock Ledger Entry` WHERE modified >= '2026-11-30 00:51:47')=0
 THEN 'PASS' ELSE 'STOP' END AS pre_migration_baseline;
ROLLBACK;
SQL
)"
[[ "$(printf '%s\n' "$audit" | tail -n 1)" == PASS ]] || stop 'Database baseline or sampled transaction drift; do not migrate'
echo 'PASS: database security, Company defaults, approved revision, zero linked drafts and sampled transaction drift'
check_source
mkdir -p "$HOME/ccpc-reviewed-scripts"
mkdir -m 700 "$MARKER" || stop 'Migration already attempted'
echo 'ACTION: one DEVELOPMENT site migration; existing full migration hooks run'
docker exec -u frappe -w "$WORK" "$CTR" bench --site "$SITE" migrate
echo 'MIGRATE COMMAND RETURNED SUCCESS: development.localhost'
echo 'HOLD: post-migration audit and acceptance pending; no issuance'
echo 'SCRIPT CONSUMED: DO NOT RERUN'
