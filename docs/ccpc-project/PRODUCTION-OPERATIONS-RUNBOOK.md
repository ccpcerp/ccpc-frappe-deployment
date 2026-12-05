# CCPC ERPNext — Production operations runbook

**Revision:** 2026-12-04 (Asia/Manila). **Status:** documentation approved for preparation; operational automation proposed, not installed or tested on the active server. Phase 1 cutover completed on operator evidence. This is the current day-to-day operating reference, not a grant of root access, maintenance approval or executable disaster recovery script.

## 1. Start here: active production and authority

Read [GitHub-first workflow](GITHUB-FIRST-DEVELOPMENT-WORKFLOW.md) and the latest [current handoff](CURRENT-HANDOFF-5.md) before acting. [Production update runbook](PRODUCTION-UPDATE-RUNBOOK.md) governs future releases; [Phase 1 execution record](PHASE1-FINAL-EXECUTION-2026-12-03.md) preserves the one-shot deployment history. Older operations/recovery guides are historical where they conflict with the current topology.

| Component | Last recorded state, not a live probe |
| --- | --- |
| Physical PRODUCTION host | ccpcerp-prod; separate from DEVELOPMENT |
| Active Frappe site | ccpcerp.local |
| Active application | Frappe 16.33.1 / ERPNext 16.34.2 / CCPC release 8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2 plus candidate-only Department repair |
| Active frontend | 172.22.0.7:8080, candidate-only internal network |
| Public routing | Caddy -> loopback socket 127.0.0.1:8080 -> candidate frontend; public page operator-confirmed |
| Active six services | MariaDB, Redis cache, Redis queue, backend, websocket, frontend |
| Original environment | Preserved, old frontend 172.20.0.7:8080; NOT current business write target |
| Worker / scheduler | Workers absent; scheduler paused and disabled |
| Boot policies | Last pre-admission observation: containers restart=no, Docker enabled, Caddy and proxy socket disabled; recheck current state |
| Existing recovery point | Pre-cutover original local and independent NAS copies verified; not a current active-data backup |

Private on-host evidence lives under /var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f. Recorded candidate data IDs are in candidate-ids.json; app IDs in startup-attempt/*.id. Proxy receipts include PUBLIC_ADMISSION_ATTEMPTED and PROXY_PING_PASS. Do not publish raw receipts, inspect output containing environment variables, site configuration, credentials or business records. Current identities must be revalidated, not guessed from names. The admission marker is irreversible evidence; never delete it. The active-target record has been enrolled and read-only revalidated on operator evidence; automatic boot/backup is not installed. Revalidate it before each operation.

## 2. Routine operation and boundaries

- Authorized staff may perform approved business activities; background-dependent workflows are not yet accepted. Avoid unattended bulk imports, reposting, or job-dependent operations until reviewed.
- Operator checks public HTTPS/login, expected active target, database and Redis health, actual websocket connection, disk/inode space, backup freshness and recent errors. Use read-only scoped checks; do not paste sensitive logs or config.
- Escalate unexpected errors, stale backups, growing queue or disk pressure. Do not auto-delete data or restart unrelated services. Changes to permissions, services, backups/restores, retention, schedules, migrations or production deployment require appropriately scoped owner approval.
- GitHub records sanitized evidence, versioned code and decisions; it is not business-data storage or a remote control plane. No paid API or Codex reporting. Local OS automation, once approved and tested, works independently of ChatGPT.

### Verified Windows-to-PRODUCTION SSH/SCP authentication (2026-12-04)

Use the existing Windows OpenSSH key explicitly. The operator confirmed that ordinary SCP without the identity option fails with Permission denied (publickey), while the command below successfully transferred active_target.py at 100%. Use this template in future operator instructions rather than bare scp. Replace only the verified local filename and the prepared private destination directory/filename for each task.

```powershell
scp -i "$env:USERPROFILE\.ssh\ccpcerp_prod_ed25519" -o IdentitiesOnly=yes -o PreferredAuthentications=publickey -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no "$env:USERPROFILE\Downloads\active_target.py" ccpcadmin@192.168.50.186:/home/ccpcadmin/.ccpc-active-probe-9002d46/active_target.py
```

The private key file remains on the trusted Windows workstation. Enter its passphrase locally when prompted; never disclose, upload or commit the private key contents or passphrase. Verify the download exists locally and the intended private destination exists before transferring. Use independently verified GitHub source hashes before executing transferred code, and root-private staging for privileged multi-file bundles. This is a transfer method, not permission to execute code or alter PRODUCTION. Keep normal SSH host-key verification enabled.

## 3. Daily backup design — proposed, not active

Use existing dedicated Synology share //192.168.50.132/ccpcerp-prod_backups, mountpoint /mnt/ccpcerp-prod_backups, root-private credentials at /etc/ccpc-prod-nas/credentials. Verify ACLs, capacity, mount source/type and credentials metadata without revealing contents. Do not reuse legacy erpnext_backups or original capture/publish scripts: those are tied to the old database, held ingress and one-shot receipts.

Proposed layout (no new share required, subject to ACL/capacity review):

```text
ccpcerp-prod_backups/
  ccpc-prod-phase1-20261203-1d8bed4df5d4e30f/  # protected historical checkpoint
  daily/<unique-date-time-run-id>/
  monthly/<year-month-and-source-run-id>/
  pre-upgrade/<release-and-run-id>/
```

Keep a separate root-private local backup directory outside Frappe native temporary backup/rotation paths. Final locations, capacity and ownership to be verified. Record source site, exact app/image identity, active-target ID, database/file consistency method, timestamps/timezone, backup schema, encryption/key recovery reference and SHA-256 hashes. Include complete MariaDB database, public and private uploaded files, recoverable site config/key, and matching deployment/recovery metadata (network, volume mapping, image availability and repair version). Preserve secure off-host copies of secrets/key and required infrastructure configuration; never commit them. Backup archives contain sensitive data, including credentials; encrypted storage/transport and restricted access are required. Verify actual key availability and restore decryption, not just filenames. Preserve exact release images or prove reproducible reconstruction including the Department repair.

### Consistency and publication procedure (implementation gate)

1. Acquire exclusive backup/maintenance coordination lock; verify host, root-owned active-target decision, expected proxy/config/site/database/mount bindings and healthy active six services. No stale-original fallback. Refuse concurrent migration, restoration or uncoordinated writers during any quiesced capture.
2. Select and test a supported consistency method on DEVELOPMENT/disposable recovery first. A transactional MariaDB dump alone does not guarantee attachment consistency; database and attachment capture must represent a recoverable checkpoint. Review engines, DDL exclusion and file-write coordination. If a short write hold is necessary, obtain separate maintenance approval and implement bounded drain/recovery; do not promise zero downtime. Do not silently activate an automatic disruptive maintenance window. No queue clearing or native backup cleanup of preserved sets.
3. Create a unique private staging set; verify all four components, archive readability, expected DB/site identity, size plausibility, checksum manifest and recovery metadata. Never overwrite earlier sets. Mark local completion only after checks and durable publication.
4. In a dedicated mount namespace temporarily mount exact CIFS share with restricted options; verify actual mount source/type and access before writing. Copy to unique partial directory; verify bytes, publish final directory and independently remount/read back read-only to validate hashes. Test actual NAS rename/durability semantics. No success if NAS copy/readback fails; keep local good set and partial evidence, unmount only own mount. Do not fall through into a local directory when NAS is absent.
5. Publish sanitized success/failure, latest verified timestamp, local and NAS status separately. Treat checksum verification as integrity evidence, not a restore test. No retention cleanup until current local and NAS verification and any due monthly publication succeed.

### Current backup readiness and reusable procedure (2026-12-04)

| Evidence | Status and reuse boundary |
| --- | --- |
| Active target enrollment and six-service identity | PASS; recheck current identity under existing lock at execution |
| Local and NAS planning capacity | PASS snapshot; refresh free space before capture |
| Dedicated daily NAS root and synthetic encrypted SMB publication/readback | PASS; reuse capability evidence, check actual mount on each publication |
| Isolated native Nginx quit, websocket-only forced exit, backend TERM and ordered same-ID restart | PASS on actual candidate image; do not repeat identical rehearsal |
| Live process/executable/launch comparison | All three executable and argv hashes match; raw config hashes reconciled by verified OCI digest chain |
| Corrected review adapter and hosted regression | 128/128 synthetic and filesystem tests PASS; 15-source bundle self-test PASS; not a live executable backup manager |
| Durable scoped approval, alternate-route/writer exclusion, partial failure recovery | Coordinated gates, first-capture integration and separately scoped recovery executor hosted-tested; one-file package verified, actual preflight and receipt issuance pending |
| First active local capture, NAS publication and independent restoration | Pending |
| Host timer, recurring interruption policy, retention and boot | Not enabled |

The exact image chain is recorded in [archive verification](https://github.com/ccpcerp/ccpc-frappe-deployment/commit/9190f09abbf9649d5e30b3575f07d7b327cbdc91). Live Docker reports the OCI index 734b2ab…; recovery reports config be17f0a…; the linked amd64 manifest and all 15 layers were verified. Do not require equal raw hashes across these stores or blindly accept arbitrary digest substitutions. The observed identity match is not a full writable-filesystem equivalence proof.

**Reviewed stop order:** close verified ingress and exclude alternate routes/writers; frontend native Nginx quit (exit 0), websocket-only forced exit (137, no OOM) only with separate exact-run owner authorization and verified drain/no clients/no writes, backend TERM (exit 0). Database and both Redis services remain running. No automatic escalation, signal retries or fallback to original. Start backend, websocket, frontend in that order, verify same IDs/readiness and current public health before publishing NAS outside downtime. Any uncertainty: preserve journal and local backup, hold or report ingress unverified, inspect actual state before separately approved recovery. The prior disposable exception does not authorize a live forced exit; recurring use is not approved.

**Next action:** owner approved disclosed first managed production backup scope in Step 7B-16; run fa4d02cb9e90c0ff0ed53ce4c0a35448, approval reference owner-chat-2026-12-04-step-7B-15-approved. Actual readiness (successful named production login, no users/integrations/other writers, close browser tabs/tunnels and retain single SSH session) must still be established before typed local attestation. Final launcher fa4d02cb9e90c0ff0ed53ce4c0a354488a1f2b21/blob 9ca31407eae0eb7e51005c0bda27241015c47ae0; transfer only launcher into existing stage, read exact bounded regular source and verify whole Git blob before sudo unshare --mount --propagation private python3 -I -B execution. Use exact approved run/ref and local confirmation; do not proceed if readiness fails. Reuse existing bundle/CA. 128 hosted tests and embedded module self-test PASS, live launcher/capture not yet observed. STOP preserves evidence, no blind retry, separate recovery scope. After local capture/HTTPS resume/NAS independent readback, operator verifies named browser login. Independent restoration, recurrence and retention still pending; no broad approval.

**Step 7B-16 first live attempt — STOP (2026-12-04):** operator reported exact launcher and corrected bundle/15 embedded blobs PASS, typed exact attestation, then `STOP: Host-to-candidate active TCP connection` and HOLD. Source order in pinned launcher `issue()` establishes failure at `mg.host_quiet(addresses)` after `public_ping`, before managed roots/receipt creation and before `execute_first` or service hold. No receipt reported; actual absence of roots and active identity still require read-only confirmation. Potential self-generated connection: HTTPS ping through Caddy/socket-proxyd may leave an upstream connection active; browser/integration or other writer not excluded. Diagnose exact candidate socket endpoints/state/process with `ss -Htanp`, verify enrolled target and absent managed roots, take baseline before any HTTP probe. Only if baseline quiet, reproduce the single pinned normal HTTPS ping and compare immediate and delayed socket snapshots. No connection killing, service restart, gate bypass or automatic retry. If reproducible, review source ordering/drain behavior and hosted regression tests before new scoped execution authorization. Preserve evidence. No successful first backup or NAS publication claimed.

**Step 7B-17/18/19 diagnostic resolution (2026-12-04):** operator closed normal ERPNext Desk and the old Windows `ssh -N -L 127.0.0.1:18080:172.22.0.7:8080` tunnel; isolated recovery VS Code remains idle and need not close. Exact staged launcher/bundle read-only diagnostic reported enrolled production identity unchanged, both managed roots absent, baseline candidate sockets 0 and SSH sessions 1, normal trusted HTTPS ping PASS, then one ESTAB host-to-frontend socket `172.22.0.1:37698 -> 172.22.0.7:8080` owned by systemd-socket-proxyd PID 1055138/fd10 immediately and at 5 seconds, zero candidate active sockets at 20 seconds, single SSH throughout. This reproduces a self-induced admission failure with no browser/tunnel active; actual first stop may also have involved those external connections. Source review confirms both launcher `issue()` and `ManualGates.before_hold()` ping before strict quiet gate. Proposed review correction: verify full quiet baseline before each admission ping; single trusted probe, bounded natural settling (no killing connections, no repeated ping, no ignoring proxy sockets), fail closed on unexpected or persistent traffic/extra SSH/expired window/changed target, full fresh strict host/app/writer checks before receipt and before hold. Preserve all post-hold gates and one-shot recovery controls. No Caddy configuration change, new backup, NAS write, service stop or scheduling. Source correction and hosted regression tests pending; do not rerun original launcher. Actual diagnostic confirms no managed root created; new exact-run live authorization after review. No repeat production diagnostic needed absent material change; refresh volatile checks in corrected launcher.

**Step 7B-20 correction implemented and hosted regression verified:** owner approved source correction/tests only. Review branch review/production-backup-foundation-2026-12-04 final c6f5696a5c403f456aeb56e7d993a779779feab2; manual_gates blob e1217217d38633a7edadd6e64a0d20e86cde49e8, final bundle f3029ee076daf6879491ac9d7051b401c3c696f1, launcher 64cad54e7252b08d06d12f7d92ab82d1d41f10b1 (33976 bytes). Both admission paths share full quiet baseline, one normal trusted HTTPS ping, bounded 30-second monotonic settling of at most one exact reviewed proxy-owned ESTAB connection from gateway 172.22.0.1 to frontend 172.22.0.7:8080, stable tuple and verified current proxy PID/executable; other observed connections, wrong owner/state, extra SSH, timeout or failed guard STOP. After settling, fresh target and strict full host/app/writer checks, and final check before receipt/hold; post-hold gates unchanged. Conservative unknown closing states may STOP; snapshot checks do not exclude future/transient traffic. Initial commit f322c0c run 47310164955 failed six synthetic assertions due to overescaped socket fixture newlines and PID regex; corrected c6f5696, added exact owner/executable positive and multiowner negative regression. Actual hosted run 47310298538 job 144963628204: Ran 136 tests in 0.161s OK, all 15 embedded source hashes/syntax/imports PASS, exact old/base package reconstruction tested. No repeat transfer of CA/bundle; only corrected launcher needed. No repeat separate production diagnostic; new run label c6f5696a5c403f456aeb56e7d993a7797 proposed, requires fresh explicit owner maintenance approval and local attestation. Source correction/hosted tests are not actual live behavior or restore proof. Do not rerun original launcher or run label. Preserve old attempt evidence; no production operations by assistant.

**Step 7B-21 corrected one-time production backup approved (2026-12-04):** owner replied Approved to the explicit corrected first capture scope (temporary ERPNext interruption, one controlled candidate websocket forced exit, same-ID app resume, HTTPS verification and NAS publication). Exact new run c6f5696a5c403f456aeb56e7d993a7797; external approval ref owner-chat-2026-12-04-step-7B-21-approved. Final review commit c6f5696a5c403f456aeb56e7d993a779779feab2 / launcher blob 64cad54e7252b08d06d12f7d92ab82d1d41f10b1; 136 hosted tests PASS, all 15 module blobs verified. Transfer only launcher as first_capture_launcher_corrected.py to existing stage, preserving prior launcher; reuse staged bundle and CA. Independent bounded regular-file Git blob verification before root exec under sudo unshare --mount --propagation private python3 -I -B. Require actual successful named production login, close all ERPNext tabs, no other users/integrations/local jobs/writers/tunnels, single production SSH; idle isolated recovery window may remain. Exact controlling terminal confirmation: APPROVE FIRST CAPTURE c6f5696a5c403f456aeb56e7d993a7797; ONE WEBSOCKET KILL; NO USERS OR OTHER WRITERS; NAMED LOGIN VERIFIED. No old run retry; fresh gates in launcher; STOP preserves evidence, do not retry; after PASS verify normal named login. Scope approval is not evidence of actual local readiness, live capture or restoration. No recurring maintenance/scheduling/pruning, original fallback, or broader recovery authorization.

**Step 7B-21A run-label transcription correction (2026-12-04):** operator reported corrected launcher and all 15 embedded sources PASS, followed by `STOP: Invalid approved run ID` and HOLD. Independently re-read pinned launcher c6f5696 / blob 64cad54e7252b08d06d12f7d92ab82d1d41f10b1: main loads verified modules then validates `[0-9a-f]{32}` before execute/trust/NAS preflight/attestation/issue. Prior proposed label c6f5696a5c403f456aeb56e7d993a7797 has 33 characters (assistant transcription error); no live execution reached, no receipt or hold from this invocation. Correct label c6f5696a5c403f456aeb56e7d993a779 is programmatically derived from first 32 characters of reviewed commit and verified against regex. Same previously approved single operation and external approval ref owner-chat-2026-12-04-step-7B-21-approved; corrected label requires explicit local typed attestation, not a new scope or blind replay. Reuse exact already transferred launcher, bundle, CA and hosted 136-test evidence. Independently verify source blob and validate label in wrapper before calling launcher; actual fresh maintenance readiness and all launcher gates mandatory. No service changes/backup/NAS write observed; STOP preserves evidence, do not retry without review. No recurring authority.

**Step 7B-22 first managed production capture SUCCESS (2026-12-05):** operator reported exact local attestation, ISSUED maintenance run c6f5696a5c403f456aeb56e7d993a779, authorization receipt SHA256 58049f6153a8d5b8aa153307758780c97fb5eb19c6fbc27f2172b4233ed88b7c, expiry 2026-12-05T03:09:30.609133+00:00, then `PASS: Local backup, HTTPS resumed and independent NAS readback` and final backup receipt. Exact backup set run_id b8233230eba346c38f202b0ec5f923af (distinct from maintenance run); class daily; captured_at 2026-12-05T01:10:10.205902+00:00 (09:10:10 Manila); manifest SHA256 84d38fb12e6d3f5ef3e6b056875f24225339ed6c4e79b553e676408c1d2aaf69; target e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb. Returned to production shell; no STOP reported. Corrected pinned launcher c6f5696/blob 64cad54e7252b08d06d12f7d92ab82d1d41f10b1 live completion reported; no independent live shell access by assistant. Local capture and independent NAS readback reported successful; this is not restore proof. Required next: normal named-user login and read-only usual records check, no test business transaction; then plan exact independent isolated restoration of this verified set, with separate authorization before recovery environment operations. Preserve local/NAS sets, receipt and journal. No repeat capture, production restore, schedule, pruning, retention or automatic recurring maintenance approved. Do not repeat previous investigations absent material change.

**Step 7B-22 named-user login PASS (2026-12-05):** owner confirmed ERPNext login works after the successful first managed capture and normal HTTPS resumption. This closes the operator login gate for maintenance run c6f5696a5c403f456aeb56e7d993a779 and backup set b8233230eba346c38f202b0ec5f923af (manifest SHA256 84d38fb12e6d3f5ef3e6b056875f24225339ed6c4e79b553e676408c1d2aaf69). Login confirmation is operator evidence; no additional business-record or transaction validation was reported. Normal production use may resume. Next milestone: review and prepare an exact independent isolated restoration using this existing NAS backup, without repeat capture or production interruption, preserving existing recovery resources and original backup. Obtain separate authorization before any recovery-environment changes. Actual restoration and automatic schedule/retention remain pending; do not schedule or prune.

**Interrupted backup:** retain the exact run receipt, consumed marker, phase journal and local set. Use the bound read-only recovery inspection (under the maintenance lock) to reconcile actual container state with the journal; never infer completion from an ATTEMPTED marker. A late stop with correct exit may be reviewed for same-ID resume; pending stops/starts or uncertain ingress require inspection, not blind retry. After public resumption a NAS-only failure does not justify service interruption or another capture. No automatic recovery action is authorized by a returned decision. The actual backup set must be verified independently of its journal. Refer to CAPTURE-PROCEDURE.md on the review branch for implementation boundaries.

### Schedule and retention — recommendations pending approval

Host systemd timer, daily 02:00 Asia/Manila, Persistent=true, one catch-up activation after missed timer events, only if active target is healthy and backup consistency gates pass. No dependency on ERPNext scheduler. Avoid overlap and repeated automatic attempts; bound runtime; alert on failure and use reviewed retry procedure. If a missed run occurs while server recovery is incomplete, skip safely and surface stale backup; do not assume persistent timer retries failures.

| Class | Proposed retention |
| --- | --- |
| Local daily | latest 7 successful daily recovery points |
| NAS daily | latest 30 successful daily recovery points |
| NAS monthly | latest 12 successful monthly recovery points |
| Pre-upgrade and original historical checkpoints | protected; explicit deletion approval only |

Monthly copy may be first successful verified daily set in each calendar month; verify an independent copy before pruning. Use completed, manifest-verified, uniquely identified days/months, not arbitrary directory names, file age, or repeated same-day runs. Never delete older good backups simply because time passes. Failed/absent backup, power failure, mount failure, checksum mismatch, incomplete monthly copy, uncertain identity or low space = **no pruning**. Prune only enumerated eligible sets inside approved roots, never symlinks, partial/unknown/protected directories, NAS snapshots or unrelated shares. Dry-run and review deletion plan before enabling retention; keep floor of good sets. If space is insufficient, alert and obtain approval rather than deleting last known good copies. NAS snapshots/versioning and a separate offline or immutable copy are recommended subject to capability and access review; the same writable NAS share is not ransomware-proof. RPO goal daily (~24 hours under successful operation); actual RPO depends on latest valid recovery point, no guarantee. RTO not established.

## 4. Power interruption and ordinary restart

If host is off, confirm power/UPS/storage/network safety before boot. Do not restore data merely because containers stopped. Until automated boot is tested, recovery is manual with explicit approval. Never use pre-cutover quiet/StartedAt checks that assume ingress held, or rerun clone/migrate/open helpers.

1. Verify actual host, local Docker daemon, root-private active-target record/receipts, exact candidate IDs, volumes, image, network and static endpoints. Hold ingress and any alternate writers; original and recovery environments must not be activated. If uncertain, stop and inspect. Check disk and database crash-recovery status; preserve logs.
2. Start only stopped active MariaDB by verified ID, wait for native health/schema and event scheduler policy. Start active Redis cache then queue and verify health/persistence; never flush queue. Verify site DB/Redis configuration and attachment mounts without exposing secrets.
3. Start stopped active backend, websocket, frontend in order; wait for readiness at each step, verify exact internal endpoints and no original/candidate cross-connectivity. Keep workers/scheduler held until separate acceptance.
4. Verify effective proxy destination 172.22.0.7:8080 and Caddy configuration; test direct HTTP and authorized local login as applicable. After explicit recovery approval, reopen correct socket only, verify normal HTTPS, named login, report and websocket. No automatic stale original fallback. Failure = hold ingress, preserve data, diagnose.
5. Review backup freshness and queued jobs, record outage/recovery evidence. After recovery, run approved backup catch-up only when all gates pass.

Proposed automatic boot service: root-private active-target manifest, exact IDs and mounts, boot-time lock, dependency/health checks and bounded timeout, fail closed (no public proxy on failed checks), no old/recovery services or automatic migration/restore. Do not simply set restart=always on all containers. Use reviewed ordering and fail-closed proxy enablement; test in isolated recovery guest, including wrong target, failed DB, stale IP, power interruption and repeated boot, then separately approve installation and controlled live reboot. Do not auto-reboot to test during business use.

## 5. Incident decision guide

| Symptom | First response | Do not |
| --- | --- | --- |
| Website unavailable | Check host, Caddy/socket, active frontend/backend, DB and Redis; hold ingress if wrong target/unsafe | Blindly restart all Docker services |
| NAS unavailable / stale backup | Keep good local and NAS sets; check mount, capacity and error; alert owner | Prune, overwrite, copy into unmounted directory |
| DB fails / suspected corruption | Hold ingress/writers, preserve logs and volumes, assess disk and crash recovery | Reinitialize DB, run destructive repair or restore over live volumes |
| Suspected compromised host | Isolate affected access under incident authority, preserve evidence and assess independent backups | Trust reachable writable backups blindly |
| Power loss | Follow section 4 | Switch to old environment |
| Bad release after public admission | Hold and reconcile actual/uncertain business writes, choose forward repair or approved restore | Revert image/database blindly |

## 6. Complete server loss / disaster recovery

Owner declares incident, records last known good time and recovery objective. Preserve failed disks/images and available transactions. Select newest verified, appropriate active-target backup (not pre-cutover original by default); confirm loss window and owner acceptance. Use isolated replacement/recovery environment with no production ingress, outgoing mail, integrations, workers or scheduler. Reconstruct matching host/Docker network, exact app versions/image and schema repair; secure config/key and DB credentials via approved custody. Restore into fresh volumes, not over production. Verify DB import, complete attachments, references, decryption, master counts, financial and stock ledger reconciliation, permissions, reports, websocket and login; test restoration with synthetic data or approved isolated copies and protect real data. Compare recoverable transactions to business evidence, reconcile missing/uncertain postings with Finance before admission. Migration only when needed and explicitly approved. Review DNS/proxy and ensure one writer target; owner signs off recovery and public admission. Verify public access and new backups; keep recovery evidence and incident log. Rehearse active-target recovery independently before claiming RTO/RPO achieved.

## 7. Background processing and scheduler

Currently disabled by design. Review exact active images, queue configuration/persistence, scheduled jobs, outgoing mail/integration side effects, pending reposting and accounting tasks. Audit without clearing or replaying. Test worker startup and queue behavior in DEVELOPMENT/isolated recovery; require idempotency, job permissions, duplicate financial operation prevention and bounded concurrency. Plan separate approval for worker activation with monitoring/stop procedure, then separately scheduler activation after review of overdue and enabled jobs and external effects. Do not activate scheduler merely to obtain backups; host timer is independent. Record successful actual worker/scheduled job evidence; no claims of full service readiness before it.

## 8. Security, monitoring and change records

Use existing authorized named accounts, least privilege and private SSH, keep secrets out of logs/Git. Restrict NAS writer to approved backup roots; review snapshot/immutable protection and recovery credentials. Monitor backup age/result, disk/inodes, DB/Redis readiness, public HTTPS, websocket, queue/job errors once enabled; choose alert destination and thresholds with owner, test missed-run alert without business writes. No external service or recurring AI cost assumed. Review access and updates regularly; apply patches through GitHub-first workflow and separate release approval.

For each incident/operation record timestamp, environment, active release/target, approved scope, sanitized actions/results, last known verified backup, failures and unresolved risks, recovery decision and GitHub commit. Do not copy raw data or secrets into GitHub. Record actual restore duration and loss window after drills.

## 9. Implementation checklist and next office visit

| Gate | Status |
| --- | --- |
| Phase 1 public page load and prior UAT | Operator-confirmed |
| Original pre-cutover backup/NAS and isolated restoration | Verified previous checkpoint; not active-target backup |
| Active target identity, backup directory, existing schedules, NAS mount/capacity | Read-only inspection and enrollment PASS; refresh volatile checks |
| Active-target consistent backup script and isolated tests | Review modules, isolated lifecycle and 122 synthetic/filesystem tests PASS; live gates/recovery pending |
| First active local + independent NAS backup and isolated restore | Pending separate approval |
| Host timer, retention dry-run and failure alerts | Pending design/test/activation approval |
| Active-target boot record, controlled boot helper and offline rehearsal | Pending |
| Live recovery/boot test | Pending separate maintenance approval |
| Workers, scheduler | Held; pending separate readiness and approval |
| Permanent Department migration patch integration | Pending GitHub-first DEVELOPMENT |

Next action: complete the pending gates/recovery in GitHub, then one consolidated live pre-maintenance verification and separate scoped maintenance approval. No repeat cutover or completed setup. See the current backup readiness table above.

**Document boundary:** this runbook records verified historical milestones and proposed operational policy, not independently verified current host health or approved destructive retention. Review and update after each tested milestone.
