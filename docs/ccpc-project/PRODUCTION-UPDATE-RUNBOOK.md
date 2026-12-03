# CCPC ERPNext — Production update runbook

**Status: working runbook, 2026-12-03.** Preparation and isolated migration recovery have passed for the first Phase 1 candidate. Live cutover and rollback commands are NOT yet verified or authorized. This is a reusable process, not an executable deployment script or approval. Use the current [handoff](CURRENT-HANDOFF-5.md) and release manifest for exact release-specific details; never reuse old paths or image tags blindly.

## 1. Release selection and acceptance
- Follow [GitHub-first workflow](GITHUB-FIRST-DEVELOPMENT-WORKFLOW.md). Verify branch, exact commit/tree, upstream versions and required local ERPNext overlay. Review business scope, permissions, duplicate prevention and financial integrity.
- Complete applicable DEVELOPMENT and disposable integration tests. Separate tested runtime behavior from static or mocked checks; preserve existing transactions. Initial Phase 1 scope is CCPC-only; RMC onboarding deferred per owner decision, all company masters preserved.
- Build once in a protected workspace, verify source pins, image labels, assets and dependencies. Export one exact image archive and record SHA256 plus OCI index/platform/config identities; no rebuild for deployment.
- See [Phase 1 manifest](PRODUCTION-RELEASE-CANDIDATE-2026-12-02.json) for the current exact candidate.

## 2. Backup and independent rehearsal
- Verify current PRODUCTION host/site, database and attachment backups, original encryption key custody, complete four-component receipts and NAS readback. Use [dedicated backup design](DEDICATED-PRODUCTION-BACKUP-RECOVERY-DESIGN-2026-10-23.md) and current handoff, not legacy commands without review.
- Restore protected backup in separate offline disposable guest with unique site/database/credentials; never expose backup or keys to GitHub/CI. Verify native restoration, attachment bytes/reference and credential decryption without printing values.
- Authorize one native migration of the isolated restored site with exact candidate. Preserve pre-migration checkpoint, logs, and attempt marker; no blind retries.
- Reconcile original identities/selected stable fields, intended master additions, transaction counts, permissions, patch logs, indexes, physical schema, party-account routing, attachment/key recovery and application connection. Record limitations. Reuse verified evidence when unchanged; repeat only if release, material data/configuration, or recovery assumptions change.
- Phase 1 evidence: 1,171/1,171 audited original masters preserved; 24 valid party mappings; nine protected Finance metadata checks; eight patches not skipped; native recovery/migration PASS. Not full database parity, browser or named-user runtime acceptance.

## 3. Preflight current production
- Read-only check actual host capacity, exact app/DB/Redis container IDs, start times, network/aliases/IPAM, mounts, runtime commands and allowlisted nonsecret environment settings. Check actual backup freshness, site flags, queues, proxy, and database activity. Do not print full environment, secrets or raw config.
- Current pilot has six manually managed containers without Compose labels; do not assume compose up can upgrade it. Preserve DB/Redis and persistent volumes. Existing socket proxy targets frontend IP 172.20.0.7:8080; preserve routing deliberately. Worker/scheduler absence and restart policy require explicit operational decisions. Recheck on every release, do not repeat full discovery if unchanged.
- Before actual cutover, plan exact old image/container preservation and matching database/site restoration; old application image alone is not rollback after migration.

## 4. Transfer and stage exact image
- Obtain bounded owner approval for transfer/load only. Use existing verified SSH identities and host keys; no SSH configuration changes or agent forwarding.
- Create unique private staging on PRODUCTION. Use direct authenticated transfer if available; otherwise relay through trusted Windows workstation using existing DEVELOPMENT and PRODUCTION SSH credentials. Verify original archive SHA256 at relay and destination. Do not transfer confidential backup unless separately authorized. PowerShell paste issue: use single commands and literal verified paths, not session-dependent variables.
- Current release: Windows and final PRODUCTION archive SHA256 both verified. Initial publickey failure resolved with existing production SSH identity: `scp -i "$env:USERPROFILE\.ssh\ccpcerp_prod_ed25519" -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes "<verified-local-archive>" ccpcadmin@<verified-production-address>:<private-staging-path>/candidate-image.tar.gz`. Use DEVELOPMENT alias `erpnext` for the source. No new key, host trust or SSH configuration changes. Use existing passphrase privately. Final archive path and exact checksum are in current handoff.
- On PRODUCTION load only verified archive under explicit approval; recheck tag absence, preserve current images and container identities/start times. Verify image identity (OCI index vs config digest according to store), provenance labels, source/overlay sample, startup and assets in disposable network-none read-only container without live mounts. No service restart or DB writes. Record pass/failure.

## 5. Cutover and rollback plan — pending validation
- Prepare exact reviewed operator scripts against observed topology; dry-run/validate prerequisites and failure handling in safe environment. Explicitly define ingress quiescence, worker/scheduler policy, queue drain, maintenance flags, fresh consistent site+DB backup and off-host receipt, old app container preservation, candidate replacement with stable network/IP and aliases, migration once, cache/assets handling, and acceptance gates.
- Obtain separate authorization for fresh backup and actual live cutover; no implied approval from GitHub commits, staging or isolated success. Do not run migration while uncontrolled writers can access site.
- Rollback before migration may use preserved old app containers with verified routing; after migration restore matching pre-cutover DB/site state and old image with ingress blocked. Reconcile before reopening. Exact commands and actual rollback acceptance remain pending; do not improvise destructive commands.
- Verify HTTPS, login, role restrictions, assets, named-user workflow, background worker decisions, financial/stock invariants and reports in approved scope; no uncontrolled live test vouchers. Resume normal access only after acceptance and owner decision. Record actual running image, backup receipts, time, results and outstanding issues.
- Keep recovery media/checkpoints and prior containers until separate retention/cleanup approval.

## 6. Repeat releases
Use this checklist and one current release manifest; update only changed facts and unresolved risks. Do not repeat initial host provisioning, setup, archive transfer or recovery tests already valid for the same release and conditions. A failed stage stops at its exact blocker; fix the blocker rather than restarting the entire process. Document actual successful commands and rollback validation after first live cutover before calling this a fully proven reusable runbook.
