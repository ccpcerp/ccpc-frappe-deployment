# Phase 3 — reuse and DEVELOPMENT acceptance gates

## Current release integration gate — 2026-12-25

**Planned hosted application integration and pre-reopening recovery milestones accepted; persistent DEVELOPMENT not yet admitted.** Exact candidate app `cf03e734be2b307249a0a15bd85a088f3d7b9777` on `review/intercompany-billing-phase3-2026-12-24`. Integration run [51727315764](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/51727315764), job159907907452, deployment ce402a97ce7b221129df0a10952f3853f5641b2d: all four previous-version rollback markers and four native upgrade markers PASS; 72 historical datasets/285 rows, 13 unique indexes, exact private pre-upgrade database/site files, named old-release material-return context, unchanged candidate and control, subsequent financial/browser/configuration regression, 77 datasets/552 rows repeat migration, 767 schema objects/23596 stored rows exact candidate recovery and all file/config markers PASS. Hosted core pins Frappe 988e54f3c4c291e2077a83809663f123731abe76, ERPNext 4048fb70e14d1843956fcdabb7c3cca75a1cbcdd. Do not repeat this same suite absent a meaningful source or test change.

### Consolidated final hosted acceptance (2026-12-25)

Latest full native run [51740611697](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/51740611697), job 159950397357, exact deployment source a02cbcc70b66e059678122345cf0f536b54c9c62, completed SUCCESS. The job log confirms all five old-asset markers (BUILD, HTTP, BROWSER, PROTECTED, CLONE), four shared Bench markers, four old-version rollback markers, eight concurrent master-change cases, 11 committed pre-draft and 16 post-draft configuration cases, positive financial lifecycle, repeat migration and complete recovery. Earlier accepted native background and other specific tests remain scoped to their own verified runs.

| Evidence | Accepted scope |
| --- | --- |
| 51727315764 | Native accepted-release upgrade and independent old-version rollback: 72 datasets/285 historical rows; 13 unique indexes |
| 51733489030 | 11 committed pre-draft and 16 post-draft invalid configuration cases |
| 51735697682 | Eight actual Item/Account master-writer-first locking/commit races |
| 51737669563 | Four shared common-config/app-list recovery checks, independent native Redis cache/queues |
| 51740611697 | Five old-source native asset rebuild and isolated named-user browser checks; complete downstream recovery 767 schema objects/23596 rows and attachments |

All are synthetic hosted evidence, not exact live release-image or live site acceptance. Old assets were rebuilt from exact source and served through shared disposable public directories; independent archived release-image recovery remains unverified. No new CI run required merely to reconfirm these results. Do not treat a source-only test as image-smoke or actual live compatibility evidence.

### Owner-approved release scope freeze — 2026-12-25

The owner approved separating the current release from continuous feature development. Freeze the candidate application at cf03e734be2b307249a0a15bd85a088f3d7b9777 (review/intercompany-billing-phase3-2026-12-24) and hosted acceptance evidence at deployment a02cbcc70b66e059678122345cf0f536b54c9c62, run 51740611697. These are reviewed candidate pins, not a production release or an immutable tested OCI image. Documentation may advance on the deployment review branch without silently changing the tested source pin.

- Current release track: D0–D5 actual DEVELOPMENT admission, exact active baseline and overlay reconciliation, scope-specific tests, necessary corrections only, actual release image and recovery verification, then separate explicit PRODUCTION approval. Financial features that lack actual master/role/policy acceptance remain disabled or excluded.
- Necessary defect fixes must be separately reviewed, committed on the release track and revalidated for affected gates; update the candidate pin and evidence explicitly. Do not merge new feature work into the frozen candidate.
- Future business feature track: separate application feature/review branches; preventive maintenance first proposed major business module. Build from the reviewed application baseline, not live uncommitted work. No maintenance schema or new task scheduling becomes a prerequisite for this release.
- Release tooling track: continue the existing schema-2 release planner branch independently. Use any new tool in the current release only after applicable acceptance; optional automation must not block an otherwise safe reviewed manual release.
- No arbitrary release date, automatic production update, merge, live execution, backup/migration authorization or weakened gate follows from this approval. Prioritize smaller accepted releases rather than accumulating unfinished scope. Tomorrow's first live step remains D0 read-only inventory once operator access is available.

### Next independent work: release manager preparation

Existing schema-2 offline release planner branch review/production-release-planner-2026-12-03 at f66951f403f61303bbc9ec3ea838ed388acda938 already contains release_plan.py, oci_verify.py, offline_check.py, release_state.py and tests; documented prior synthetic suites 17,18,15 methods (not newly rerun; do not claim unique total). Earlier schema-1 manifest prototype at 0a711a256d3917394e9474567548d3fd845b7af3 is superseded for further work. Reuse schema 2; do not create parallel release managers. Next offline work: independently trusted scope/evidence provenance and durable approval/attempt receipt design, fail-closed concurrency/interruption tests, then actual DEVELOPMENT archive and active-target inventory when access returns. Existing planner always returns HOLD and deployment_authorized false; preserve this until a separately authorized operational adapter is verified. Phase 4 label remains informal pending confirmation of original scope; follow existing PRODUCTION-RELEASE-AUTOMATION-DESIGN.md. No automatic production deployment or extra paid automation.

Important: the hosted pre-upgrade pin bf7cad04 is not established as the live DEVELOPMENT pin. Last recorded live source 8b05ebe on Dec 2, with three approved ERPNext modified files (banking/yarn.lock, item.json, item.py). Historical host/container paths must be reconfirmed. Do not assume physical separation of DEVELOPMENT and PRODUCTION; independently identify the actual production environment before any live operation. No assumption that clean upstream hosted core equals local overlay.

### Consolidated operator sequence (all live changes separately gated)

| Gate | Action | Admission |
| --- | --- | --- |
| D0 | Read-only source/site inventory | Prepared; no operator receipt |
| D1 | Reconcile actual app/core/overlay, every site sharing the checkout, runtime/service/queue topology, current release ancestry, pending work, patch prerequisites and effective permissions | Pending D0 |
| D2 | Fresh private matched database, public/private files, site configuration and shared bench configuration backup, encryption key and old source/asset recovery; independently restore in controlled non-production environment | Separate approval |
| D3 | With writes and background work held and all affected sites identified, separately approved exact candidate checkout/build and native migration, no core overwrite, no merge | Separate approval after D1/D2 |
| D4 | Read-only migration/ledger/permission and service health; named role and controlled synthetic UI transaction UAT, PHP / moving average, stock, cross-company authority, paired invoices and correction, no duplicate business transactions | Separate approval for writes; no automatic feature enablement |
| D5 | Reconcile and record exact release evidence, preserve rollback, approve reopening only within accepted scope | Pending |

D0 script: `scripts/development/operator/ccpc_dev_phase3_readonly_preflight_20261225.sh` at commit a91673025812fb74815e37c6061c39a1810af3e3. Inspect only historical exact DEVELOPMENT host/container/compose labels, host/container app HEAD, clean/dirty indications, three known ERPNext overlay file hashes, image identity and configured site count/DB target uniqueness, maintenance/scheduler/key-presence flags. No database connection, Git fetch/checkout, backup, writes to site config, restart or migration. No configuration values or credentials printed. Not yet syntax/runtime tested on the operator host; stage via reviewed delivery process after exact-byte verification; stop on mismatch. D0 is inventory only, not proof of effective DB isolation or runtime health. Review output before issuing any additional script. Do not discard tracked or untracked work even if it blocks the candidate. No PRODUCTION operations.

Rollback is pre-reopening only: do not reverse by code switch alone after migration. Hold all writes; use a matched pre-upgrade backup and exact old source/assets only under separate approval. Once business writes resume, restoring old SQL would lose new records: preserve them and plan reconciliation/forward repair, no automatic overwrite. Shared Bench common-config/app-list recovery and old-code native asset rebuild/browser smoke now passed in hosted scope; exact live release-image and actual shared Bench recovery still unverified. Finance tax/protected reconciliation policy and actual calendar require explicit acceptance or bounded disabled scope. Accepted master-change scenarios do not cover reverse ordering, other concurrent masters, valid alternate masters or concurrent site configuration edits. No paid automation or self-hosted runner.

## Accepted evidence
Hosted native run 50704688409 and regression 50704688402 on 04513d25f47c9a572bc6eb92004e589bd57cf54d passed. Native run 50699645984 passed twice. This is synthetic Frappe/ERPNext only, not CCPC application or live acceptance. PR 47 remains draft.

## Reuse boundary
The existing exact-key image cache is image-only: immutable build image, bounded archive, manifest, input hash, image identity, dependency inventory and Python base layers. Its self-contained digest is not a signature; authorized repository writers and GitHub cache scope are the trust boundary. Never treat a cache as a production release artifact. Current input fingerprint includes workflow and verifier; changes invalidate cache. MariaDB/Redis service tags and runner toolchain are not fully immutable.

Database reuse remains a separate proposed gate. Do not publish SQL, site configuration, credentials, user/auth/session records, Redis contents or runtime container/volume exports. First prove a second independent restore from the same private allowlisted seed within one hosted run, with distinct credentials and Redis endpoints, exact source/target comparisons, no cross-database access, and independent teardown. Reject mismatched provenance and unexpected inventory. Only after review of data classification and access/retention policy consider cross-run publication. A cache is not a backup.

## DEVELOPMENT preflight (read-only)
1. Establish exact host/environment identity, compose project and site; do not infer from directory names. Confirm production identity separately and avoid commands that enumerate secret values.
2. Record app and deployment repository branch, HEAD, upstream and porcelain status. Stop on dirty/untracked work or divergence; no pull, switch or reset.
3. Record exact running image IDs, app versions, service roles, mount identities and network boundaries without dumping environment variables or site configuration.
4. Compare to reviewed pins and document differences, including custom CCPC app compatibility. Confirm backup/recovery evidence and approved test scope before any mutation.
5. Prepare a separate reviewed DEVELOPMENT-only procedure; test migrations, queue admission, scheduler, permissions, accounting/inventory transaction integrity and rollback. No production operation or merge implied.

## Historical next implementation (superseded by consolidated acceptance above)
Independent same-run private restore testing has advanced substantially. Persistent confidential database publication remains deferred pending separate storage and access review. No publication, live operations or PR merge authorized by this document.

## Proposed cross-run trust and retention policy (review required)
- Keep SQL and seed packages private to the current runner until publication is separately reviewed. First exercise cross-run verification using a non-sensitive synthetic fixture only.
- Consumer must obtain expected producer repository, exact workflow path, commit, run ID and attempt from an independently trusted source, not the downloaded manifest. Require successful producer conclusion and an explicitly approved ref; reject fork/PR producers for persistent reuse. A manifest digest alone does not authenticate the producer.
- Evaluate GitHub-native artifact attestation availability for the repository and plan before choosing a mechanism. Do not add paid services or broaden workflow token permissions without review. If unavailable, retain same-run private restores until an approved alternative exists.
- Proposed storage: repository-scoped Actions artifact, shortest practical retention (one day for initial fixture), explicit artifact ID, no fallback to latest or prefix matches, no shared cache for database content. Verify repository visibility and access policy before upload. Treat repository readers with artifact access as potential recipients; do not rely on artifact naming for secrecy.
- Consumer fails closed on missing/expired artifact, mismatched identity, digest or inventory. Rebuild privately instead of weakening verification. No live data, credentials, site config or Redis payloads; no production deployment.
- Acceptance requires negative tests for wrong producer, wrong commit, failed run, wrong artifact and tampering, plus successful independent consumer verification. This proposal is not authorization to publish SQL.


### Storage decision gate — verified 2026-12-21

Independent public fixture transfer passed (50781885971); actual public repository rejection policy passed (50782159405). Do not treat these as database package authentication or confidential storage acceptance. Recommended next architecture: separate private repository running both producer and consumer locally to that repository, avoiding cross-repository artifact credentials in public workflows. Public repository remains authoritative for deployment source; private workflow must pin reviewed public source commit and independently verify package identity. Before provisioning, obtain owner approval, verify plan/quota and access, set short retention, and test with harmless fixture only. Do not introduce PATs, secrets or paid services into public workflows. Alternative: retain same-run private rebuilds, defer cross-run database reuse, and proceed with remaining development validation. No publication until integrated fail-closed guard and explicit approval. Standalone policy test is not an integrated guard.
