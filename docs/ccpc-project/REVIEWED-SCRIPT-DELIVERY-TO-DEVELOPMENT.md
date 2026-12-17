# CCPC ERPNext — Reviewed GitHub-to-DEVELOPMENT script delivery

**Approved by the owner on 2026-10-15.** This procedure replaces repeated Windows browser download → PowerShell SCP transfers **for newly authorized, reviewed operator scripts** when Ubuntu's access to the private GitHub repository is confirmed. It **does not** grant ChatGPT SSH access or let commits execute automatically. The operator retains the final execution step.

## Scope and prohibited actions

- **GitHub is the authoritative source** for committed script bytes and application code; this document is a delivery/runbook procedure, **not** an authorization to run an unrelated script, repeat a one-shot diagnostic, submit stock/GL, change accounts, migrate, restore, or deploy.
- DEVELOPMENT and PRODUCTION are physically separate servers (owner confirmed 2026-11-25); never use this workflow to modify PRODUCTION, its containers, databases, credentials, configuration or backups.
- Never switch branch, reset, stash, pull, fetch into, or otherwise alter the persistent DEVELOPMENT application's protected checkout. Preserve untracked `AGENTS.md`. Use a **separate, private staging directory** in the operator's home, not the bench or app directories.
- No GitHub push-triggered execution, self-hosted GitHub Actions runner, cron auto-executor, unaudited agent, unrestricted SSH delegation, paid API service or stored server secrets. Never pipe remote script content directly to `bash`.
- Script review must exclude credentials, database exports, site_config, production records, secrets, sensitive endpoint configuration, unreviewed instructions, backups and unnecessary logs. Both CCPC repositories were verified private on 2026-10-15; private visibility is **necessary but not sufficient** for storing an operational script.
- Explicit task-level approval is still required before any business-data write or other high-risk operation. A previously used one-shot filename, even with the same checksum, must **not** be run again. A fresh review and new consent are required for each distinct mutating test.

## Windows PowerShell paste failure — 2026-12-11

Repeated operator transcripts show multiline blocks arriving in reverse line order, leaving the `>>` continuation prompt. Exact clipboard/terminal cause is unverified. Do not paste multiline PowerShell blocks for this operator. Press Ctrl+C until the normal `PS ...>` prompt returns; issue one physical command line at a time and check its output before proceeding. Explicitly distinguish local Windows PowerShell from VS Code Remote SSH Linux Bash (`gani@ccpcerpserver`). For private CSV transfers, locate the exact local file first, verify its expected SHA256 with a separate single-line Get-FileHash command, then use a single-line scp command with StrictHostKeyChecking=yes and the verified DEVELOPMENT SSH alias and exclusive private destination. Verify remote bytes/hash before execution; never infer transfer success from a printed PASS alone. Keep private data out of GitHub. For longer operator procedures prefer reviewed pinned GitHub scripts, not multiline clipboard pastes. Single-line workaround proposed; successful transfer not yet confirmed.

## Phase 1 — verify Ubuntu's existing *read-only* access before rollout

Log into the **Ubuntu host** as the normal operator (not root) and run this **single nonmutating command**:

```bash
GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10' git ls-remote git@github.com:ccpcerp/ccpc-frappe-deployment.git refs/heads/docs/ccpc-checkpoint-2026-10-10
```

Expected: one line ending `refs/heads/docs/ccpc-checkpoint-2026-10-10`, with a 40-character commit hash (which is **not** the application's feature commit). If authentication fails, a trusted `known_hosts` key is missing, or the output is empty, **stop** and report the safe error text. Do not disable SSH host verification, copy private SSH keys into ChatGPT, insert a GitHub token into shell commands/URLs, paste verbose credential output, or assume an HTTPS clone will authenticate. We can separately assess an already-installed credential helper or read-only GitHub deploy key after observing this check; credential changes require their own approval and careful separation from PRODUCTION.

The command runs `git ls-remote` against a private repo and neither writes files locally nor alters Git branches. Only the operator performs this test; ChatGPT cannot reach the private `192.168.50.166` server directly through the GitHub connector.

## Access checkpoint: Ubuntu GitHub SSH probe PASSED — 2026-10-15

**Operator-returned evidence:** Running the exact Phase 1 `git ls-remote` from `gani@ccpcerpserver` returned
```text
27b37bd25f10c0568a668f8bd608dc38b2111f23        refs/heads/docs/ccpc-checkpoint-2026-10-10
```
The connected GitHub tool independently verified the **same** branch HEAD `27b37bd25f10c0568a668f8bd608dc38b2111f23` at the time of the operator test. Noninteractive SSH authentication and strict host-key checking thus succeeded for this private repository **at that moment**, without a new token/key change. **Note:** this branch HEAD may advance as documentation is updated; do not permanently pin it for all future script downloads. This proves repository advertisement/readability, **not** permission to execute anything or that every future `git fetch` will succeed; stage the first reviewed future artifact by exact SHA and verify it on Ubuntu before claiming the full delivery path is tested.

**Current gate:** Phase 1 complete. Phase 2 requires a **new sanitized, expressly reviewed and approved operator script** committed with exact file/commit SHA; no already-consumed Material Issue diagnostic is eligible for replay. No server code run, new script staged, branch checkout modified, cron/runner installed, or PRODUCTION operation performed by this access verification.


## Phase 2 — review and publish a newly authorized script

1. Review the exact source and permissions, business/transaction scope, backup preconditions, rollback/failure handling and disallowed side effects. Store only the sanitized script in a reviewed branch of `ccpcerp/ccpc-frappe-deployment` (a separate path for operator artifacts, not custom application source). A GitHub commit of documentation/scripts is **not** a deployment or execution approval.
2. Fetch the committed blob back through the GitHub connection, verify its text matches the reviewed source, and record **full 40-character commit SHA**, **repository-relative path**, **64-hex SHA256 of the file's exact UTF-8 bytes**, source branch and one-shot execution scope in the current handoff. Keep secrets and exported archives outside GitHub.
3. Before each run, inspect relevant GitHub commits and obtain the **separate explicit consent for that one operation**, stating the target isolated site, expected mutation or rollback-only behavior, and what to do after failure.
4. The operator stages the file using the authenticated Git channel without changing the live DEVELOPMENT checkout. An independently staged file must **not** be executed before the pinned SHA256 comparison succeeds. Use an exclusive filename and owner-only permissions; stop rather than overwriting any prior file.

## Phase 3 — isolated staging pattern (only after Phase 1 PASS)

This template is for a **future approved script that has actually been committed and pinned**. Set the four upper-case values to the exact facts supplied with that script. It stages the file **but deliberately does not execute it**:

```bash
set -euo pipefail
umask 077
APPROVED_BRANCH='REPLACE-WITH-REVIEWED-BRANCH'
APPROVED_COMMIT='REPLACE-WITH-FULL-40-HEX-COMMIT'
APPROVED_PATH='REPLACE-WITH-REPO-RELATIVE-PATH'
APPROVED_SHA256='REPLACE-WITH-FILE-64-HEX-SHA256'
# Validate every pin and restrict scripts to the designated reviewed directory.
[[ "$APPROVED_COMMIT" =~ ^[0-9a-f]{40}$ ]]
[[ "$APPROVED_SHA256" =~ ^[0-9a-f]{64}$ ]]
[[ "$APPROVED_BRANCH" =~ ^[a-zA-Z0-9._/-]+$ ]]
[[ "$APPROVED_BRANCH" != *..* && "$APPROVED_BRANCH" != /* && "$APPROVED_BRANCH" != *//* ]]
[[ "$APPROVED_PATH" =~ ^scripts/development/operator/[a-zA-Z0-9._/-]+[.]sh$ ]]
[[ "$APPROVED_PATH" != *..* && "$APPROVED_PATH" != /* && "$APPROVED_PATH" != *//* ]]
OUT_DIR="$HOME/ccpc-reviewed-scripts"
REPO_URL='git@github.com:ccpcerp/ccpc-frappe-deployment.git'
mkdir -p -m 700 "$OUT_DIR"
TMP_DIR="$(mktemp -d "$OUT_DIR/.fetch.XXXXXXXX")"
GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10' git -C "$TMP_DIR" init -q
GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10' git -C "$TMP_DIR" fetch -q --depth=1 --no-tags "$REPO_URL" "refs/heads/$APPROVED_BRANCH"
test "$(git -C "$TMP_DIR" rev-parse FETCH_HEAD)" = "$APPROVED_COMMIT"
FILE_NAME="$(basename -- "$APPROVED_PATH")"
test ! -e "$OUT_DIR/$FILE_NAME"
MODE="$(git -C "$TMP_DIR" ls-tree FETCH_HEAD -- "$APPROVED_PATH" | awk '{print $1}')"
[[ "$MODE" = '100644' || "$MODE" = '100755' ]]  # Reject symlinks/submodules.
STAGED_TEMP="$(mktemp "$OUT_DIR/.stage.XXXXXXXX")"
git -C "$TMP_DIR" show "FETCH_HEAD:$APPROVED_PATH" > "$STAGED_TEMP"
test "$(sha256sum "$STAGED_TEMP" | cut -d' ' -f1)" = "$APPROVED_SHA256"
chmod 600 "$STAGED_TEMP"
ln -- "$STAGED_TEMP" "$OUT_DIR/$FILE_NAME" # Fails if destination exists.
rm -- "$STAGED_TEMP"                   # Removes only our verified temporary filename.
printf 'STAGED AND VERIFIED, NOT EXECUTED: %s\n' "$OUT_DIR/$FILE_NAME"
```

**Review note:** The template intentionally leaves its dedicated hidden `.fetch.*` repository for operator inspection instead of deleting anything automatically; tidy only those exact owned temporary folders later under a separately reviewed housekeeping step. The `APPROVED_PATH` must be reviewed as an exact relative path under `scripts/development/operator/`; the staged file basename must be unique. The template checks the branch, pinned commit, file SHA256 and blob mode, and rejects `..`, leading `/`, untrusted refs and symlink blobs. If staging fails or an existing output file is present, stop and do not execute. This is a manually reviewed template, not a hardened installed fetch service. **Do not paste placeholder values as executable instructions.**

## Phase 4 — separate manual execution

Only after a successful staging confirmation, explicit one-operation authorization, and review of the run's current prerequisites may the operator run an exact `bash "$HOME/ccpc-reviewed-scripts/<approved-new-script-name>"` command. Check all error/output lines. Never auto-retry. The agent must record **operator-reported**, independently supported PASS/STOP results in GitHub, distinguishing transactional rehearsal from committed business effects. No background scripts, automatic deployment or server access is created by this runbook.

## Current status — FIRST READ-ONLY DELIVERY AND EXECUTION VERIFIED (2026-10-15)

- The owner approved the **GitHub-to-DEVELOPMENT delivery workflow**. Noninteractive SSH `git ls-remote` to the private deployment repository **PASSED** with strict host-key checking.
- A new read-only script and preparation plan were published on `review/material-issue-first-commit-preparation-2026-10-15`, exact reviewed commit `d7e1d0361c14b7ea406479271fb15377ec7b94cd`. Script path: `scripts/development/operator/ccpc_material_issue_delivery_readonly_check_20261015.sh`, exact UTF-8 SHA256 `d81fa05afdef07bf059ccc21c6e9a9bea2eb77195b1a542cd1b95841ddbfd9a6`.
- On 2026-10-15 the operator reported `STAGED AND VERIFIED, NOT EXECUTED` from the private `$HOME/ccpc-reviewed-scripts` directory. In a separate step they reran the SHA256 check and manually executed the staged file. The output was **`PRIVATE GITHUB READ: PASSED`**, **`PINNED MATERIAL ISSUE SOURCE BRANCH: VERIFIED`**, **`DELIVERY PREPARATION READ-ONLY CHECK: PASSED`**, and **`NO ERPNext SITE, DATABASE, DOCKER, BACKUP OR PRODUCTION OPERATION PERFORMED`**.
- Thus the **first manual pinned GitHub → isolated Ubuntu stage → checksum verification → read-only execution** workflow is successful for this script. The GitHub connector independently reverified branch and source bytes, but cannot access the operator's host or independently audit its filesystem.
- The identity-safe rollback-only Material Issue integration diagnostic previously succeeded but **all SQL was rolled back**; it was one-shot and **must never be rerun**. The owner approved **review/preparation only** for a future committed one-unit issue. No commit-capable harness is yet prepared, staged, executed or authorized. Future business-affecting scripts still require fresh review, exact hashes, backups/identity checks and explicit one-operation consent. No PRODUCTION or persistent DEVELOPMENT changes, stock/GL posting or automation were authorized.

### Private equipment rehearsal delivery and first runtime STOP — 2026-12-11

Operator confirmed the single-line Windows PowerShell discovery, hash and strict-host-key SCP workaround succeeded. Remote CSV checksum matched the Windows copies, private file mode was set, exact launcher and harness Git blobs verified, both Python sources compiled and unprivileged local Docker access passed. Do not repeat transfer or staging. Approved one-shot launcher at e001387f7017690cd8e1784ed82182033b873118 passed host, image pins, 111-row private input and live 17-row baseline, then stopped with `Preexisting container identity/state changed`. Subsequent operator inventory shows all four newly created lab containers stopped (app 137, DB/cache/queue 0), five lab volumes retained, only four ID files in private receipt directory and no site/install/import logs. Existing seven running containers still listed running. Full original container fingerprint and equipment snapshot equality not established: first launcher kept baseline only in memory and its finally verification can mask primary error. Mount list ordering is a hypothesis, not a confirmed cause. Preserve first attempt, no blind retry or cleanup. Next inspect Docker event history for existing lifecycle changes and repeat read-only fingerprint sampling with complete mount entries canonically sorted; retain network and lifecycle comparisons. Correct future launcher to save private baseline and field-level differences, preserve primary and cleanup errors separately, and use a separately reviewed fresh attempt namespace only after reconciliation and authorization. No production action or full-batch import proven.

### Mount-order defect correction — 2026-12-11

Operator Docker event history shows only the four new lab containers created/started/stopped; no preexisting lifecycle events reported in the captured interval. Ten read-only inspections of all twelve existing containers demonstrated differing mount order for four containers (2, 3, 2, 2 variants), but exactly one canonical complete mount inventory for every container. Confirmed comparison defect; strong explanation for prior STOP, not conclusive retrospective equality because original baseline was not saved. Revised launcher commit 4d06772853a71b064772f643b4f7e7f10ad45dff, blob 9d7c8b18d7d8cdaa619f2651b69de7e3381b4e65, independently read back: canonical full mount entries preserving multiplicity, private baseline and difference receipts, primary error recorded before cleanup, fresh r2 namespace and distinct retry approval token. Copied fingerprint synthetic regression 18/18 PASS (all six permutations, identity/lifecycle/mount/network changes, duplicate and removal). No revised runtime or full-script syntax test yet. Prior lab objects retained. Final first-attempt equipment snapshot equality cannot be reconstructed from lost baseline. Retry requires explicit fresh authorization and pinned staging; reuse existing CSV and images, no production access or cleanup. Shutdown timeout behavior unchanged. No data imported in first attempt based on receipt inventory; no production authorization.

### Second private equipment rehearsal PASS — 2026-12-11

Owner explicitly approved second one-shot attempt. Operator returned complete successful runtime receipt for corrected launcher 4d06772853a71b064772f643b4f7e7f10ad45dff: exact host/images/111 private input rows and live 17-row baseline; fresh loopback-only app/DB/Redis namespace and pinned patched source; fresh Frappe/ERPNext/CCPC installation; minimal organizational fixtures (not accounting setup); empty equipment baseline and all ten links; 111 native payloads without blocking warnings; 111 native success logs and stored records; all 1998 imported fields reconciled, including 245 blank numeric defaults; full-batch PASS; live 17-row snapshot and existing container identities unchanged; private lab objects and logs retained, no deletion. Final HOLD marker follows successful shutdown and final snapshot checks in launcher. Actual operator-reported positive native DB integration, not independent connector runtime inspection. No repeat of positive rehearsal necessary absent material changes. Second execution authorization consumed. Preserve both labs, private CSV, and private receipts; no data or private digest committed. Blank numeric defaults are not measured zero. Still pending: separate bounded negative native import lifecycle (duplicate/invalid link/partial success/retry), technical review of unresolved specifications, production release/duplicate/recovery/authorization gates. No production import or accounting readiness inferred. No new backup or transfer required for this checkpoint.

### Synthetic negative native importer preparation — 2026-12-11

Reviewed exact Frappe importer.py and data_import.py at 988e54f3c4c291e2077a83809663f123731abe76 and app controller at c55ee4dea61b23baf65291b928ff35132aa6a5cb. Native blocking warnings stop the whole batch before processing; existing valid links with incompatible organizations reach controller validation; successful rows commit individually; fully logged Partial Success/Error retry deletes prior failure logs and skips successful row indexes, so preserve unchanged attachment/order and reconcile before retry. Warning early return does not reset importer flags; test harness resets them explicitly. Synthetic-only harness scripts/development/operator/ccpc_equipment_native_negative.py at 422a14bfe33a2edeaade51a7d8bce0a08938e09e blob 06a9486574f62ee2352c40c19b8a7d72284f3118 checks fresh baseline, native seed, missing-link warning with valid companion row, duplicate attempted overwrite, mismatched Company/Department and Section, valid/disabled-section/valid partial result, enable synthetic Section then retry identical attachment and preserve successful rows/logs, successful replay and final four-row count. No raw data needed. Separate launcher scripts/development/operator/ccpc_equipment_negative_lab.py at 5f4ca57f718361a68ddae2666cf01dac18fb1fdf blob 26a3065b553dc6911f41a8368333bc627fd80d4e adapts successful corrected launcher with new namespace/site/db, exact harness and image/source pins, fresh isolated volumes and lo-only network, protected live 17-row snapshot and all existing container fingerprints; no CSV, no use/restart/delete of either retained lab, retain new private logs. Exact source readback for both verified, not syntax/runtime tested. Fresh synthetic organizational empty-baseline assumption is fail-closed and not independently proven for every fresh install. Separate execution approval needed; stage exact source and compile before authorized run. No hosted CI trigger, actual test execution, production work, or code change to application. Negative import results pending; do not infer actual worker/scheduler execution or accounting readiness. Positive full-batch rehearsal remains complete.

### Actual synthetic native negative importer acceptance PASS — 2026-12-11

Owner explicitly approved separate synthetic one-shot execution and returned complete runtime PASS/HOLD receipt for pinned launcher 5f4ca57f718361a68ddae2666cf01dac18fb1fdf (blob 26a3065b553dc6911f41a8368333bc627fd80d4e) and harness blob 06a9486574f62ee2352c40c19b8a7d72284f3118. Exact local host/images, synthetic harness, fresh loopback-only app/DB/Redis and patched source, fresh Frappe/ERPNext/CCPC install verified by launcher. Six actual native acceptance scenarios passed: nonexistent link blocked whole import including valid companion; duplicate insert rejected with full existing row unchanged; mismatched existing Company/Department/Section rejected; partial success committed valid rows only; same unchanged attachment retry after correction of disabled synthetic Section imported failed row only, preserving prior complete rows and successful logs; successful import replay left records/logs unchanged. Harness final four synthetic records count passed. Live persistent DEVELOPMENT full 17-record equipment snapshot and preexisting container fingerprints unchanged, final HOLD after shutdown and verification. This is operator-reported actual synchronous native importer/database evidence, not hosted CI, not an actual worker/scheduler job or general interruption/concurrent retry guarantee. No additional positive or planned negative rehearsal needed absent material change. Preserve all three labs, private logs and CSV; no deletion or replay, authorization consumed. No private dataset, credentials or digest committed. Next review technical specification uncertainties and permanent release composition (including existing Department correction), then plan separately approved production read-only source/schema/permissions/org links/collision/backup-readiness checks and separate production deployment/import authorization. No production change, new backup, migration, merge or accounting readiness inferred. Native insert-only recovery must reconcile actual DB identities and log outcomes against unchanged row order before any approved retry; interruption with incomplete logs is outside this acceptance.
