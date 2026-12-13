# CCPC reusable hosted integration platform

This directory is versioned test infrastructure, not a live deployment package.
Use the branch-scoped native background workflow as the current entry point.
The Dockerfile builds only archived pinned Frappe and ERPNext sources; the
workflow logs source revisions and image identities. Fresh per-run service
containers, credentials, site data and queues must remain disposable. Do not
cache or publish a container snapshot, sites directory, database, Redis
payloads or configuration containing credentials.

## Verified platform and planned reuse

The initial nine-service synthetic lifecycle passed at review commit
9afda6b99b55d8cc92a905ab74a6f13c34edbba4 (run 49068008125).
The next build stage resolves the Node, Python and nginx image tags to exact
repository digests before use; records architecture, pinned source commits,
Dockerfile and dependency-input hashes; and inventories resolved Python package
versions and Node version from the built image in a networkless container.
No site or Redis state enters this evidence. The inventory is not yet a fully
resolved dependency lock or authorization for cross-run cache reuse. Review it
before enabling reuse; no fallback to an unmatched cache.


- Versioned image and eventual nine-service topology definitions, shared
  test fixtures and independently authenticated runtime observations.
- Reuse immutable build layers only after establishing an exact cache identity
  covering base image digest, source commits, dependency locks, architecture
  and Dockerfile. Verify provenance and rebuild on mismatch. Hosted cache
  retention/quotas are not guaranteed. No paid service or external registry
  publication is authorized by this design.
- Generate deterministic synthetic fixtures from reviewed source. A future
  baseline must be demonstrably synthetic, free of credentials and Redis job
  payloads, integrity-pinned and restored to fresh per-run volumes. Never
  reuse dirty test state or silently clear an unresolved queue.
- Reusable workflow interfaces and versioned test cases for application,
  worker/scheduler, admission, backup and restore. Keep exact commit and
  image evidence; no automatic merge or release.

## Fidelity and release gates

Hosted CI is the first gate: actual pinned Frappe/ERPNext and CCPC app when
integrated, real MariaDB/Redis, all nine services, proxy, simulated dedicated
storage, isolated NAS protocol fixture and failure injection. The current
background slice does not yet provide all these capabilities.

Second gate: construct a redacted production compatibility contract using
separately authorized read-only inspection (application revisions, image
digest and platform, engine versions, mount topology/options, proxy policy,
NAS protocol/identity and permissions). Never upload raw inspect environment,
configuration secrets, live backup contents or private business data. Match
the hosted profile where practicable; any approved exact production-image
transfer must follow a separately reviewed custody and licensing/security
procedure.

Third gate: run exact reviewed acceptance against DEVELOPMENT or an isolated
recovery/staging environment, with distinct resources and verified identity.
Use a sanitized synthetic site, separate credentials, independent NAS test
path and non-production traffic. Verify actual storage, route, permissions,
recovery and rollback. No live mutation simply because CI passes.

Fourth gate: separately approved production release, with backup, verified
rollback and narrowly scoped preflight/acceptance. No production runner,
automated deploy, service recreation, migration or data change from hosted CI.
Do not represent any preceding gate as equivalent to production acceptance.
