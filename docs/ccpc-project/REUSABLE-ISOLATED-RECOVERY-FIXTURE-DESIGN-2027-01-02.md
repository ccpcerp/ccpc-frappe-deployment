# Reusable isolated recovery fixture design

Owner approved proceeding with design and implementation on January 2, and requested reusable VM infrastructure. This is design scope, not host allocation or live activation/import authority.

## Reuse existing assets, not completed test state

Reviewed existing controller `scripts/development/operator/ccpc_prod_rehearsal_clone_20261202.py` and DEV controller `scripts/development/operator/ccpc_dev_recovery_clone01_dec01_control_20261201.py`. The existing architecture already uses a 60 GiB QCOW2 chain: original Ubuntu cloud image, original disk, prepared recovery baseline, and independent writable clone overlays. It also has read-only seed and offline media. No reinstall assumed necessary, but installed app/image versions and baseline condition must be verified before reuse.

Preserve the November 24 DEV recovery clone and December 2 production rehearsal clone. The latter retains 113 equipment records and verified SQL. Do not repurpose it, revert it, snapshot a running disk for a clean fixture, modify the shared backing chain, force shared access to a locked disk, or bypass existing one-shot controller guards. An existing DEV recovery clone is not presumed disposable or suitable.

## Proposed reusable design

- A separately identified offline test VM with private directory, separate standalone base image and independent writable test overlay; no host shares, network interfaces, or production connectivity. Reuse the known prepared recovery baseline only after an independently verified safe offline copy procedure; if that cannot be established while existing guests run, defer or use separately supplied trusted offline media. No modification of the current backing chain. The independent base must not depend on any existing live writable disk.
- Prepare a *prewrite application/database fixture* from separately verified authorized backup and matching application version. A generic Ubuntu recovery baseline alone is not a genuine prewrite ERPNext fixture. Verify actual starting state and configuration, then clean guest shutdown and immutable checkpoint with independent hashes. Test-only identity and genuinely generated evidence; never impersonate production.
- For each test cycle use a new writable overlay from the immutable verified fixture checkpoint. Fresh run ID, private journal and receipt; retain successful and failed test evidence. No automatic removal or in-place rollback of prior test overlays. Archive or retire only with separate review.
- Distinguish reusable OS/dependency base, release-specific fixture state, and per-test writable state. Refresh release-specific backup, metadata, schema and version pins as required; do not assume an old checkpoint represents a current production target.
- Initially plan 8 GiB RAM, four vCPUs, 60 GiB virtual capacity; owner reported 19 GiB available RAM, 616 GiB available storage, 16 logical CPUs. Recheck current load, disk allocation including standalone image and overlays, KVM, owner and exact path/disk/guest identity before allocation; existing workloads must retain headroom. No resource allocation performed.
- Acceptance requires read-only source provenance and independence review, reviewed dedicated launcher, no-network/host-share checks, real test enrollment and receipts, independent backup and file comparisons, and state-specific operational tests as specified in EQUIPMENT-REMAINING-OPERATIONAL-ACCEPTANCE-2027-01-02.md. No claim of production readiness from a fixture.

## Next implementation input

Use the existing reviewed controllers' status modes and read-only baseline file metadata to establish inventory. No reading guest password files or private data contents, no live disk conversion or forced image inspection, no new VM launch. Then decide whether a genuinely independent reusable base can be prepared safely without disrupting the verified guests. Actual VM creation requires the separate reviewed procedure and approval. Existing source archives remain preserved; no further piecemeal delivery. Earlier blocked production import orchestration remains blocked, no bypass.
