# Equipment release: remaining operational acceptance

Status: **not approved for live activation or import**. This is an acceptance/evidence specification, not an execution runbook.

## Accepted evidence — do not repeat

- Exact candidate application e7882b2f80e55b8b94bc6edfb13ed0381a335a90 and 111-record private manifest.
- Historical actual native isolated metadata, patch, import (111 rows / 1998 values) and application rollback/reactivation with 113 records preserved.
- Owner-observed Jan 2 exact current native SQL match to retained post-import checkpoint, recorded in d383a70e584772de7878e437cde835a113863750.
- Actual temporary-file lock behavior and historical embedded dependency correction; integration 53252778889, companion 53252778884.
- Post-metadata journal/outcome/guard-order source tests, actual disposable Docker and MariaDB regressions: [53256291442](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/53256291442), job 164924847520, 31 tests OK; [53256291489](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/53256291489) SUCCESS. Accepted executor blob 201f237beb3b8f55758d1f55683f00363bf1fae4, source commit a748e5238e63ee968b69bdffa2996467cbff0295.
- Existing private guest CCPC-PROD-REHEARSAL-20261202 is already post-import. Preserve its runtime, root-private evidence, original archive and two-file delta. The delivered executor is older than the accepted post-metadata inspection revision. Do not transfer additional revisions piecemeal.

## Distinct missing acceptance evidence

| Area | Evidence already available | Missing acceptance |
| --- | --- | --- |
| Prewrite recovery admission | Actual disposable container transitions, bounded shutdown, durable journal, SQL fixture, lock descriptor | Genuine separate prewrite target, authenticated operator receipt and current held ingress, exact target enrollment, actual checkpoint and attachment comparison in the same admitted recovery |
| Post-metadata inspection | Source tests for exact journal/observed metadata/patch combinations, SQL/schema comparison | Actual native held observation under authenticated receipt and complete runtime; independently verify consumed authorization, cutover backup and current config/attachments; inspect only, not recovery authorization |
| Post-metadata operational recovery | Previous post-import image compatibility and full SQL preservation in separate native rehearsal | State-specific approved procedure for original metadata, metadata-only committed or patch committed, preserving authentic observed state; no prewrite recovery after write evidence |
| Public admission | Synthetic sequence and failure hold, previous native HTTP/socket checks | Exact separately approved actual ingress and normal certificate/hostname/named-login checks, durable outcome and failure hold |
| Successor backup | Actual fixture dump, independent file artifact verification and freshness classification | Supported actual successor-targeted backup procedure with genuine writer exclusion and independent physical NAS readback; no assertion that predecessor checkpoint is current |
| Production import | Native isolated 111-row atomic import and rollback already accepted | Supported reviewed production procedure with separate explicit authorization; previously blocked orchestration remains blocked; no substitute direct invocation or scheduler workaround |

## Separate prewrite fixture specification

Use a distinct disposable test target with its own identity, network/storage and genuinely generated enrollment, approval and journals. A reviewed fixture implementation must bind the actual test target and preserve the existing host and post-import guest. It must not spoof production hostname, operator, predecessor hash, private receipts, or expected production topology. A fixture-specific adapter is not proof that the production-pinned caller accepts a live target. If only test callbacks are exercised, label that result as such.

Required independent observations: exact original/candidate IDs and profiles, unchanged data service identities, real shared-lock exclusion, genuine checkpoint with SQL/config/public/private attachment fingerprints, actual ingress and writer boundary, durable failure markers, recovery-specific approval, original readiness and preserved data on completion. Include missing/wrong receipt, interrupted transition and evidence drift refusal. Record which observations were actual and which were substituted. No repeat of the accepted 111-row import. Do not allocate or modify a host/guest until its capacity, independence and approved test scope are reviewed.

## Release decision

Do not substitute a test count for the missing operational procedure. The project has no approved executable production import path at this checkpoint. A qualified ERPNext/deployment administrator must review the remaining operational procedure and confirm how the authentic evidence and separately authorized production window will be established. This is a request for review, not an instruction to bypass a blocked operation.

No further terminal commands are required for the current verified guest. Production remains unchanged, with 0 of the 111 new rows imported. Next implementation should target a named missing acceptance item, or explicitly record why it cannot be completed; do not repeat generic source packaging or accepted regressions.

## Read-only inspection evidence update — implementation pending acceptance

Implemented 5e5dd0dfd6acd64b3d0334575060d6a40fdb3fb5 (executor blob 9fe4ff80933ffee59cc74da39d41aa8105441d68). The authenticated post-metadata inspect branch now requires the exact pinned recovery evidence library via an inspection-only argument and the existing independently retained activation receipt digest; verifies the historical enrollment and consumed authorization using existing authenticate_activation_receipt, exact checkpoint journal and original backup history, original or recorded conditional local/NAS receipts, local cutover archive manifest and normalized historical SQL digest, and current configuration/public/private attachment equality. Rechecks consumed evidence and current runtime around native observations and protected SQL/schema comparison, re-verifies actual local backup artifacts/files before and after. No actual physical NAS readback or continuous writer exclusion claimed; no automatic action, fresh backup, restore, patch, import or deployment added. Actual synthetic MariaDB fixture extends prior captured artifacts to test this new helper, including historical SQL fingerprint, target/run mismatch, attachment/configuration drift and artifact corruption rejection. Actual production-pinned caller still not tested end-to-end. Equipment activation review [53260051203](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/53260051203) in_progress/pending; CCPC background processing review [53260051186](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/53260051186) in_progress/pending. Existing post-import guest untouched; defer further delivery until final reviewed scope. Prior blocked production import orchestration remains blocked. Separate genuine prewrite fixture, state-specific operational recovery and physical successor backup/import review remain outstanding. No live changes.
