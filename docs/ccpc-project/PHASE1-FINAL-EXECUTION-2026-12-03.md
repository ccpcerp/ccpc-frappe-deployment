# Phase 1 final execution — candidate-only proxy topology

**Owner approved preparation only, 2026-12-03.** This is the current release-specific execution draft, superseding all previous dual-network, original-endpoint replacement and shared-volume plans. Do not execute the old command planner. Exact corrected synthetic tests PASS on DEVELOPMENT (operator-reported 2026-12-03). Live execution remains HOLD until operator staging, final preflight and explicit operation-specific approvals. Production remains online. No rebuild, repeat recovery migration or repeat offline endpoint rehearsal needed.

## 1. Exact immutable bundle

Source commit [de2be96](https://github.com/ccpcerp/ccpc-frappe-deployment/commit/de2be963340447c8c60a1e6fa2d3963bd0837377), all files under scripts/development/operator. Exact readbacks verified. Original ten-file bundle verified on DEVELOPMENT; revised startup synthetic PASS, proxy STOP NameError, recovery not reached. Corrected seven loader-bearing scripts to supply verified __file__ to exec namespaces; cascading blob pins updated. Three unchanged files retain prior evidence. All seven corrected scripts now passed fresh self-tests and all ten file hashes matched in DEVELOPMENT workspace /home/gani/.ccpc-phase1-corrected-test-L0vrVv1x. No Docker/DB/systemd operations. This clears the synthetic-test gate only. Earlier source bundle edcddd9 is superseded.

```text
5d5cfe9f24a77776c8b57defbb398c3322c4384e ccpc_phase1_capture_backup.py
74085dd65ff1d99d2f2ccff13b513d840fdbecca ccpc_phase1_hold_ingress.py
2b1a519eaa8f97fa9fac8f164642b315b53b61c6 ccpc_phase1_publish_backup.sh
e0682141c73e9222e4f93c4535642815a9105a59 ccpc_phase1_config.py
77197b52c92e9daea4083742457c390a823b5c8c ccpc_phase1_clone.py
6b0441ce124b241b3f21fd816949427e9aa6b410 ccpc_phase1_migrate.py
3c76644f045956c2656908d036c6b1663966a9c6 ccpc_phase1_acceptance.py
7a1c616b81edfaa9876a3f9324369b8ef329032c ccpc_phase1_start_apps.py
ff9dbaaa526eb99e1510d034f0c5ead8eada23a1 ccpc_phase1_proxy.py
fd3190a40a0f7f5e8490bcf49c0221d8ed748de2 ccpc_phase1_recover_original.py
```

Consolidated staging: use a fresh mode-0700 operator directory (not the app checkout); download each file directly from the pinned commit, check its Git blob against this manifest, then stage the complete verified bundle into a fresh root-owned mode-0700 directory, files mode 0600, verify all ten blob hashes again from root-owned copies. Never run root scripts from a user-writable location. No embedded credentials, no piped remote shell, no overwrite. Synthetic PASS recorded; next stage the exact bundle on PRODUCTION and run the read-only hold preflight, not hold. The pre-existing private run at /var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f must not be recreated or copied.

DEVELOPMENT test procedure (completed): stage the corrected ten-file bundle in a new private directory, verify all hashes, then run hold_ingress, clone, migrate, acceptance, start_apps, proxy and recover_original Python self-tests with python3 -I -B. Nested loader tests now explicitly traverse the complete chain. Synthetic failures in the revised higher-level scripts show a traceback; live failures retain sanitized diagnostics. No Docker, database or systemd operations. Three unchanged helpers retain prior synthetic evidence.

## 2. Execution sequence (not blanket approval)

After staging and verification, run the hold helper's read-only preflight. Check current inventory (18 preserved original/recovery + 3 empty candidate data services), exact host/daemon/identities, site and NAS capacity, private credentials present without display, idle DB/events/queue and no other writer/ingress. Confirm maintenance schedule and request drain with users. Confirm no direct non-proxy route to either application endpoint and no external integrations or tunnel users except named UAT operator. Recheck original unit/socket effective configuration and binary path, candidate internal IPAM/availability, and current user inventory/role expectations. If anything diverges, HOLD. Do not start a new maintenance window to troubleshoot setup.

From the verified root-owned staging directory, use the following commands individually, reviewing each output and obtaining its explicit live approval. Tokens are guard strings, not owner authorization. Python is isolated; do not set PYTHONOPTIMIZE, which would defeat probe assertions. No command runs automatically.

| Gate | Command | Required evidence |
|---|---|---|
| Preflight | `sudo python3 -I -B ccpc_phase1_hold_ingress.py preflight` | exact inventory, idle DB/queue, no stops |
| Maintenance | `sudo python3 -I -B ccpc_phase1_hold_ingress.py hold --approval HOLD-ORIGINAL-INGRESS-FOR-BACKUP` | socket/service inactive, three original apps stopped, others preserved |
| Consistent backup | `sudo python3 -I -B ccpc_phase1_capture_backup.py capture --approval CONSISTENT-BACKUP-ONLY` | private fresh capture and manifest |
| Independent NAS | `sudo unshare --mount --propagation private bash ccpc_phase1_publish_backup.sh CONSISTENT-BACKUP-NAS-ONLY` | separate RO readback receipt |
| Clone | `sudo python3 -I -B ccpc_phase1_clone.py clone --approval CLONE-TO-CANDIDATE-ONLY` | exact target, restored baseline and attachment/config checks |
| Migrate | `sudo python3 -I -B ccpc_phase1_migrate.py migrate --approval MIGRATE-CANDIDATE-ONLY` | actual master/patch/attachment/key/credential checks |
| Metadata audit | `sudo python3 -I -B ccpc_phase1_acceptance.py audit` | four cost centers, account/department/party deltas, protected Finance metadata/indexes |
| Metadata acceptance | `sudo python3 -I -B ccpc_phase1_acceptance.py accept --approval ACCEPT-SCOPED-ACCOUNTING-PERMISSIONS` | owner acceptance marker, named-user UAT still pending |
| Candidate apps | `sudo python3 -I -B ccpc_phase1_start_apps.py start-apps --approval START-CANDIDATE-APPS-ONLY` | stable 172.22.0.7, three listeners, negative original data connectivity |
| Restricted local UAT | `sudo python3 -I -B ccpc_phase1_proxy.py local-uat --approval ENABLE-RESTRICTED-LOCAL-UAT-NO-BUSINESS-WRITES` | effective candidate-only config, maintenance off, scheduler disabled/paused, HTTP pong, public socket still held |
| Named-user acceptance | Manual checklist below | explicitly accepted, no business writes |
| Stage proxy | `sudo python3 -I -B ccpc_phase1_proxy.py stage --approval ACCEPT-LOCAL-UAT-STAGE-PROXY` | original unit saved, exact scoped override, effective destination verified, both units inactive |
| Public admission | `sudo python3 -I -B ccpc_phase1_proxy.py open --approval ADMIT-PUBLIC-BUSINESS-WRITES` | durable admission-attempt marker, local proxy HTTP pong; immediately verify public URL |
| Release record | Update GitHub with actual scoped results | actual live acceptance, residual risks; no credentials or records |

The private run markers are one-shot. STOP means preserve state and diagnose, never rerun a partially executed action or remove its marker. Do not open ingress on any failed gate. No original data/volume overwrite, no removal of containers/images/recovery resources, no worker/scheduler activation, no business writes during restricted UAT.

## 3. Local acceptance (before public admission)

Restricted access only: use the existing trusted SSH connection from an authorized operator workstation with a loopback-only local port forward to 172.22.0.7:8080. Example on the workstation using the already verified production SSH alias: ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18080:172.22.0.7:8080 EXISTING_PRODUCTION_ALIAS. Do not expose the forwarded port or change firewall/Caddy. The frontend pins FRAPPE_SITE_NAME_HEADER=ccpcerp.local. Verify site selection, redirects/cookies and login without weakening browser security; if the site requires secure cookies/HTTPS or direct UAT cannot be confined, HOLD for a reviewed private TLS/UAT route. Do not route the public URL to candidate just to make UAT work.

In an isolated browser session, use the existing authorized named accounts only (do not create users, reset passwords, change roles, upload files, save/submit/cancel documents or send email). Verify login/logout, Desk navigation, built JS/CSS loaded without errors, private attachment authorized read/unauthorized denial, actual WebSocket/Socket.IO connection and reconnect (not merely TCP), and browser errors. Confirm expected role and company scope from the current approved mapping; compare allowed vs denied company/report/Finance access for representative Stockroom, Finance checker, requestor/approver and ordinary user roles **where those actual named accounts exist**. Verify no unauthorized direct Finance DocType list/read/REST access and intended authorized mediated paths, using safe read-only calls. Review the four approved day-one reports, including Department Material Consumption, for correct company restriction, columns, filters and expected empty-state/totals. Do not invent report names or user roles; use the exact release and approved UAT definitions. Record per-case PASS/FAIL/NOT TESTED without usernames, credentials or business data. Missing essential account/permission evidence is HOLD, not PASS. Transaction workflow integration was exercised separately in DEVELOPMENT; actual new business posting is deliberately excluded here to preserve rollback. Session/login audit metadata may change on the candidate; no financial, stock or master changes permitted. Confirm no uncontrolled writers and business writes remain zero, not merely row counts. Operator acceptance is an attestation, not a script proof of permissions.

## 4. Proxy and rollback

All six candidate services remain only on their internal network. Proxy socket remains 127.0.0.1:8080. The original service unit and public Caddy configuration are retained; only a dedicated 90-ccpc-phase1.conf override changes ExecStart target to 172.22.0.7:8080. Exact original target 172.20.0.7:8080; no original IP reassignment or original network attachment. Existing socket activation and unit status observed; actual override semantics and application HTTP not yet runtime tested. The proxy helper verifies effective command and exact staged bytes. On partial staging/daemon-reload failure, HOLD and inspect recorded originals and exact drop-in; no broad systemctl revert or override deletion.

**Before public admission and only if owner verifies no business writes:** close all restricted UAT tunnels and hold writers. If proxy staged successfully, run the separately approved `sudo python3 -I -B ccpc_phase1_proxy.py restore-held --approval CONFIRM-NO-WRITES-RESTORE-PROXY-HELD`. Verify old effective target and both units inactive. Then run `sudo python3 -I -B ccpc_phase1_recover_original.py recover-original --approval RECOVER-ORIGINAL-CONFIRM-NO-BUSINESS-WRITES` with separate recovery approval. This covers a captured backup and original apps all stopped, including partial candidate startup with all created app IDs recorded. Verify local original HTTP, old bindings, data baseline, preserved resources, named-user login and owner acceptance; only then separately approve starting the original socket and verify public URL. Do not discard candidate data. If failure before fresh backup or partial original stop, use the earlier pre-import contingency in PRODUCTION-UPDATE-RUNBOOK.md; if partial rollback, unrecorded app or changed proxy, HOLD for exact-state review instead of retrying. None of these multi-service procedures has been runtime-tested.

**After PUBLIC_ADMISSION_ATTEMPTED or any actual/uncertain business write:** immediately hold ingress and candidate writers under explicit incident authority; preserve both data sets and logs, reconcile transactions against the candidate, and choose forward repair or reviewed data recovery. The public marker is deliberately conservative, including failed admission attempts. Never remove it to bypass the guard. Never automatically switch back to stale original DB. Keep NAS backup and both sets of resources.

## 5. Controlled reboot recovery (manual first)

Observed on 2026-12-03: all 21 containers restart=no; Docker enabled; Caddy and proxy socket disabled; other startup mechanism not established. No automatic reboot readiness claimed. Do not enable restart policies, Caddy/socket or new unit during Phase 1 preparation; preserve current settings, no reboot test now. Document active target and exact six identities (candidate data IDs and startup app ID receipts after admission, or original IDs before admission). A durable operator release record must distinguish active candidate vs original; a public admission attempt without final acceptance is ambiguous, HOLD rather than select original by default.

After a real reboot/power outage: (1) verify exact host, local Docker daemon, root-private receipts and active-target decision; ensure socket/service and any alternate ingress are held; verify persistent volumes, network, IPs and expected image/config/labels of recorded active six, and absence of unapproved writers/old app activity. Do not rerun maintenance/clone/migration scripts or use before.json StartedAt checks meant for the pre-cutover run. (2) With separate recovery approval, start only stopped active DB by recorded ID; check native socket health, expected schema and event scheduler OFF; start active cache then queue, verify PONG/persistence and inspect queued jobs without clearing. (3) Verify effective site DB/Redis bindings, scheduler held, attachment availability and expected image, then start backend, websocket and frontend one at a time by exact IDs; check TCP/HTTP, actual stable address (candidate .7 or original .5/.6/.7), mounts and no original/candidate cross access. No workers. (4) Check expected proxy target and Caddy configuration, start Caddy if required under approval, with public proxy still held. After local acceptance and explicit approval, start only the correct socket and verify public HTTPS/login. If any state is ambiguous or health fails keep ingress held, no automatic fallback. Do not start old or recovery environments unless separately required and authorized.

Automatic boot recovery is a subsequent reviewed implementation: active-target manifest, ordered health checks and fail-closed ingress, explicit enablement decision, test of power-loss/partial-start behavior in disposable environment first. Do not simply set restart=always for 21 containers or enable the proxy before readiness. Manual procedure is not automated or proven.

## 6. Final acceptance boundary

Current scripts are drafts with exact GitHub readback, not runtime proof. Before downtime: new synthetic tests, consolidated private staging and preflight, explicit decision on required named users and local tunnel/HTTPS path. Actual fresh backup/NAS, candidate import, native migrate, named-user permission checks, HTTP/WebSocket/assets, proxy open and recovery remain runtime gates. No claim of production readiness or automatic reboot recovery yet.
