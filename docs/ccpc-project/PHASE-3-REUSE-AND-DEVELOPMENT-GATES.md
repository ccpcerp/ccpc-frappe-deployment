# Phase 3 — reuse and DEVELOPMENT acceptance gates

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

## Next implementation
Inspect private seed export/restore boundaries and implement independent repeat-restore acceptance before considering persistent database caching. No publication, live operations or PR merge authorized by this document.

## Proposed cross-run trust and retention policy (review required)
- Keep SQL and seed packages private to the current runner until publication is separately reviewed. First exercise cross-run verification using a non-sensitive synthetic fixture only.
- Consumer must obtain expected producer repository, exact workflow path, commit, run ID and attempt from an independently trusted source, not the downloaded manifest. Require successful producer conclusion and an explicitly approved ref; reject fork/PR producers for persistent reuse. A manifest digest alone does not authenticate the producer.
- Evaluate GitHub-native artifact attestation availability for the repository and plan before choosing a mechanism. Do not add paid services or broaden workflow token permissions without review. If unavailable, retain same-run private restores until an approved alternative exists.
- Proposed storage: repository-scoped Actions artifact, shortest practical retention (one day for initial fixture), explicit artifact ID, no fallback to latest or prefix matches, no shared cache for database content. Verify repository visibility and access policy before upload. Treat repository readers with artifact access as potential recipients; do not rely on artifact naming for secrecy.
- Consumer fails closed on missing/expired artifact, mismatched identity, digest or inventory. Rebuild privately instead of weakening verification. No live data, credentials, site config or Redis payloads; no production deployment.
- Acceptance requires negative tests for wrong producer, wrong commit, failed run, wrong artifact and tampering, plus successful independent consumer verification. This proposal is not authorization to publish SQL.


### Storage decision gate — verified 2026-12-21

Independent public fixture transfer passed (50781885971); actual public repository rejection policy passed (50782159405). Do not treat these as database package authentication or confidential storage acceptance. Recommended next architecture: separate private repository running both producer and consumer locally to that repository, avoiding cross-repository artifact credentials in public workflows. Public repository remains authoritative for deployment source; private workflow must pin reviewed public source commit and independently verify package identity. Before provisioning, obtain owner approval, verify plan/quota and access, set short retention, and test with harmless fixture only. Do not introduce PATs, secrets or paid services into public workflows. Alternative: retain same-run private rebuilds, defer cross-run database reuse, and proceed with remaining development validation. No publication until integrated fail-closed guard and explicit approval. Standalone policy test is not an integrated guard.
