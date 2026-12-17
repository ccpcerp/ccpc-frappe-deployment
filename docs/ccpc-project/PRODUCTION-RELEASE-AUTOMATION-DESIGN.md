# CCPC ERPNext — repeatable production release automation

**Design revision:** 2026-12-03. Owner requested faster, less manual updates while away from the office. **Status: proposed implementation contract, not installed, not runtime-tested, and not authority to deploy.** Current Phase 1 remains online under its recorded limitations.

## 1. Objective and existing implementation review

Convert the bespoke Phase 1 procedure into a reusable, host-local release manager. Build once; test the identical image; stage before downtime; automatically execute the reviewed checks and approved maintenance sequence; stop at the admission gate. Keep GitHub as source of truth and DEVELOPMENT physically separate. No production credentials or real backup data in CI, no remote CI production runner, no automatic production deployment on merge, no paid AI integration.

Existing scripts/deploy.sh and scripts/rollback.sh call scripts/modules/deployment.sh, which backs up .env, updates its image tag, deploys Compose containers, waits, migrates and checks health. scripts/modules/database.sh restores .env on failed migration; it does not roll back database changes. The admitted Phase 1 containers are manually managed on an isolated network, not the legacy Compose stack. Do not run either legacy entrypoint against this production. Preserve historical scripts for their existing users; replace the production path only through reviewed, tested tooling.

Reference [current operations runbook](PRODUCTION-OPERATIONS-RUNBOOK.md), [production update runbook](PRODUCTION-UPDATE-RUNBOOK.md), [historical Phase 1 execution](PHASE1-FINAL-EXECUTION-2026-12-03.md), and [handoff](CURRENT-HANDOFF-5.md). Phase 1 app release 8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2 plus live Department correction is the known baseline, not proof of a clean source-reproducible active image/schema. The permanent Department patch must be integrated and idempotence tested before the next applicable release.

## 2. Proposed operator experience

Commands below are **interface examples, not existing runnable commands**. Release ID identifies an immutable manifest, not a mutable tag.

| Stage | Proposed command / action | Human decision |
| --- | --- | --- |
| DEVELOPMENT preparation | ccpc-release prepare <release-id> | Approve reviewed release/build scope if required |
| PRODUCTION staging | ccpc-release stage <release-id> | Bounded transfer/load approval; no downtime |
| Readiness | ccpc-release plan <release-id> | Read concise report of prerequisites, scope, expected downtime drivers and recovery path |
| Maintenance | ccpc-release deploy <release-id> | Explicit release-specific approval covers the reviewed backup, hold, replacement and migration sequence; no blanket authorization |
| Final acceptance | ccpc-release admit <release-id> | Separate explicit approval after acceptance; public access becomes write-capable |
| Status / incident | ccpc-release status <release-id> | Read-only status; recovery is separate, explicitly authorized |

Prefer one consolidated pre-maintenance approval for known staging/cutover scope rather than reasking for each already authorized successful substep. Keep the final admission decision. Changed manifest, failed gate, unexpected topology, migration scope, capacity, downtime or recovery assumptions require new review. No routine command prompts for secrets in chat; use existing authorized workstation/host credentials. Operator runs only the reviewed host-local command; no agent has unattended production control.

## 3. Immutable release contract

Generate a versioned manifest on DEVELOPMENT from approved committed sources, including:
- Release ID, predecessor active-target manifest digest, exact CCPC/Frappe/ERPNext and deployment-recipe commits, tree and overlay fingerprints, base image and relevant toolchain pins, Department repair integration and expected schema/patch state.
- Exact tested OCI index/platform/config identities, architecture, image archive SHA-256 and sizes, and a manifest checksum or approved signature verified via independent trusted channel. Never accept latest tags or silently rebuild on production.
- Explicit change classification, schema/data migration requirements, source diffs including hooks/patches/fixtures/DocTypes/overlays, accounting/security risk, approved company/functional scope, expected invariants and relevant test evidence tied to exact image/source.
- Tested backup/restore method, expected pre/post schema and data checks, app/DB/Redis/worker compatibility, maintenance and admission gates, rollback eligibility and recovery constraints.
- Approval bound to exact release/manifest and current predecessor. No secrets, private data or credentials in manifest/GitHub. Private run records hold protected runtime identifiers and receipts.

Build once in isolated DEVELOPMENT build workspace with pinned source and no live mounts or credentials. Reuse safe build cache and immutable tested image, not stale artifacts. Run relevant unit/integration/concurrency/permissions/ledger tests and image smoke; only use a private isolated recovery environment for real production backup rehearsal. GitHub Actions may run bounded source-only tests when authorized; never deploy directly from Actions or copy production data there. Reuse unchanged proof with explicit rationale, rerun affected tests and restore rehearsal whenever material assumptions change. Record precise PASS/FAIL/NOT TESTED, not just command exit status.

## 4. Release paths — risk-based, not one-size-fits-all

| Class | Candidate strategy | Safety requirement |
| --- | --- | --- |
| Application-only, proven schema/data compatible | Replace only required app containers using staged image; retain active DB/Redis/site volumes | Prove no migration, patch, fixture, metadata, asset or worker incompatibility; Frappe changes often require migration even without explicit DDL. Backup and tested rollback still required. |
| Normal schema/data update | Prefer tested controlled maintenance update of active data with fresh matching DB/site recovery point and preserved previous app image/metadata; migrate once | Rehearse exact release against isolated restored active backup; test restore and replacement; stop writers, no public ingress during migration, review data/attachment consistency. Do not select this route until actual topology and recovery procedure are verified. |
| High-risk major version/DB engine/large destructive change | Parallel candidate with separate database/site volumes, restore/clone from final consistent checkpoint and controlled routing cutover | Full isolated rehearsal; verify final snapshot freshness and no divergent writers; preserve old resources; accept longer maintenance where necessary. |

Do not repeat the initial full-host provisioning or clone of old pre-cutover database for ordinary releases. Never use two writable application versions against the same database without an explicitly proven compatibility protocol. Ordinary upgrades may be faster with in-place migration, but cannot be assumed safe: MariaDB DDL may commit even when migration later fails. If release classification is uncertain use the more conservative route or HOLD. Do not automatically optimize away a required migration.

## 5. Orchestration and failure model

Before downtime (automatic, non-disruptive where approved): validate exact release and active-target identity; capacity; backup freshness and restore proof; image archive and provenance; transfer/stage using existing authenticated channel (manual workstation relay remains valid); isolated image smoke with no production volumes/network; expected proxy, mount, schema, queue and worker policies; preview exact changes; record per-gate receipts. Prepare required runtime adapters and recovery instructions before authorizing maintenance. No production pull from mutable branches.

Maintenance (one approved operation): acquire shared exclusive maintenance/backup/boot lock; revalidate volatile prerequisites and owner approval; hold ingress and alternate writers, drain requests and jobs according to tested policy; quiesce site as needed; capture one fresh consistent active-target DB/files/config/key recovery point with independent NAS readback; never substitute a stale daily backup for final pre-change checkpoint. If checkpoint fails, no migration. Preserve previous image/container spec and runtime metadata. Apply only approved release path. Mark mutation/migration attempted durably before execution; migration once with exact image and site. Verify patch/schema/index/metadata and selected stable master, attachment, permission, accounting and stock invariants; start only intended services and verify correct endpoints, asset generation, configuration and health. Keep queue/scheduler policy unchanged unless separately approved. Provide restricted named-user read-only UAT where needed. Do not manufacture financial or stock transactions on live production. Stop at final gate with public ingress held. If maintenance flag is temporarily off for restricted UAT, enforce network/writer isolation.

Admission (separate approval): recheck actual release, healthy active target, current receipt hashes, previous approval, completed UAT and no uncontrolled writes; record admission-attempted durably before opening correct proxy. Verify local and external HTTPS/login and affected workflows, record active-target decision atomically; recovery authority must know new target. Do not automatically revert after any actual/uncertain admission. If public smoke fails, hold ingress and reconcile. On successful completion output compact sanitized summary (release IDs, time, checks, backup receipt references and residual risks); operator records GitHub handoff during active conversation. No auto reporting or secrets.

Persistent state machine (suggested):
PREPARED -> STAGED -> PREFLIGHT_PASS -> MAINTENANCE_APPROVED -> INGRESS_HELD -> CHECKPOINT_VERIFIED -> MUTATION_ATTEMPTED -> MIGRATION_VERIFIED_OR_PROVEN_NOT_REQUIRED -> RESTRICTED_UAT_PASS -> ADMISSION_APPROVED -> ADMISSION_ATTEMPTED -> LIVE_VERIFIED.

Each stage has an immutable input digest, bounded action and durable root-private receipt (atomic write/fsync, attempt before action, explicit failure). Never resume by merely seeing a prior PASS if current invariants differ. status inspects current state without mutations. Resume allowed only for specifically safe idempotent read/transfer/preflight stages after reconciliation. Interrupted or uncertain mutations require human review, not rerun. Fail closed; no generic auto rollback, force-removal, volume deletion, queue flushing, script download-and-root-execute, or broad Compose recreation. Preserve partial state and evidence.

| Failure boundary | Required response |
| --- | --- |
| Stage/preflight before hold | Leave current live service unchanged; fix only failed stage |
| Hold/backup before mutation | Keep ingress held; under approved tested recovery path verify original active release unchanged and reopen only on acceptance |
| App replacement before DB changes | Verified compatible previous app/config recovery may be allowed under separate approval, no uncertain DB state |
| Migration/mutation attempted | Hold; reconcile; forward repair or separately approved restoration of matching fresh DB/files/config/image in isolated or new target; no image-only rollback |
| Admission attempted or any actual/uncertain writes | Hold; reconcile business transactions; no stale database fallback; approved recovery only |

## 6. Implementation order and tests

1. **Foundation first:** verify active-target receipts and live identity; establish root-private durable active-target manifest, shared lock, active backup and restore, boot recovery. Existing Phase 1 original-target helpers must not be repurposed blindly. Finish permanent Department patch through GitHub-first DEVELOPMENT; no live server changes while owner away.
2. **Read-only planner/manifest validator:** reusable release contract, exact image/provenance checks, topology/compatibility checks, human-readable plan and sanitized evidence. Pure tests for missing/duplicate/invalid fields, wrong predecessor/site, mutable tags, incompatible class, mismatched hashes, absent test/backup evidence; no mutating host access.
3. **Build and stage adapters:** isolate build, preserve existing dirty DEV work, verify source pins and exact archive, unique root-owned staging and no overwrite; test duplicate run, corrupt archive, unexpected platform, unavailable transport, capacity failure. Reuse existing authenticated transfer and tested build recipe after review; optional registry only by separate decision, no new service needed.
4. **Maintenance/admission coordinator:** implement adapters for verified active topology (manual containers first; future managed Compose conversion is separate project, not a release prerequisite). Test stage gates, lock contention, wrong host/container/network/volume/image, interrupted writes, missing receipt, failure at each stage, post-migration/admission no-fallback, multiple runs. Exercise real Docker/MariaDB in isolated DEVELOPMENT/recovery, not just mocks. Verify bounded drain and restoration of exact image/DB/files/key, actual proxy/WebSocket and representative permission checks. Never authorize a release based on synthetic tests alone.
5. **Pilot and measure:** choose a small real reviewed update; rehearse end-to-end; record transfer/build duration outside downtime, actual maintenance hold duration, recovery duration and manual interventions. Obtain specific production approval; compare to prior process and fix bottlenecks. No promised zero downtime or fixed minutes before actual measurements. Keep the independent active backup and boot recovery work first in priority; automation design can progress in parallel without live changes.

## 7. Decision and status

This design reduces repeated manual command handling, not the actual work of data protection, migration or testing. Target operator experience: prepare/stage and one readiness report before maintenance, one consolidated release execution, restricted acceptance and one final admission. No current production code, scripts, timers, configuration, NAS or business data changed. All CLI examples remain proposed; actual adapters, approval binding, recovery and tests must be implemented and reviewed. Current priority remains active backup verification (Step 7A-01), then tested reliability foundations and the release manager. Update this document and the handoff as real capabilities are delivered.
