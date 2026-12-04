# Production backup manager — offline foundation

Owner approved development/testing on 2026-12-04, including daily 02:00 Asia/Manila and 7 local daily / 30 NAS daily / 12 NAS monthly retention policy. Installation, live capture, maintenance, mount writes, restoration, timer activation and deletion remain separate approvals.

## Implemented

`backup_set.py` checks five exact artifacts (database.sql.gz, public-files.tar, private-files.tar, site-config.json, recovery.json), manifest.json and COMPLETE. Schema 1 binds ccpcerp.local, a separately supplied 64-hex active-target identifier, unique 32-hex run ID, daily/pre-upgrade class, aware capture timestamp, sizes and SHA-256. COMPLETE contains the manifest SHA-256 followed by newline. Local and second copy must match exact manifest bytes and each artifact; reject symlinks, nonregular/empty files, unexpected members, wrong target and mismatched/changed bytes. Never prints artifact contents. This is a provisional flat format; no live producer yet.

Offline usage in trusted stable private directories only:

    python3 -B -m unittest -v test_backup_set
    python3 -I -B backup_set.py LOCAL_SET SECOND_SET --target EXPECTED_ACTIVE_TARGET_SHA256

The verifier has no capture, mount, copy, cleanup or privileged operations. Distinct directories are NOT proof of independent storage; CLI always reports independent_mount_verified=false, restore_verified=false, deletion_authorized=false. Artifact names/hashes are not SQL/archive semantics, encryption, completeness of source, writer quiescence, or manifest authorship evidence. Trusted parent paths are required; not a hostile concurrent filesystem parser.

Retention preview groups verified daily receipt inputs by distinct Manila dates or months; pre-upgrade excluded, same-day duplicates do not consume another day, duplicate run IDs rejected. Monthly grouping is a preview of daily sources, not a monthly publication or validation mechanism. Caller must establish source provenance, current successful independently verified local/NAS/monthly sets, approved roots and mount identity before any future deletion design. No deletion implemented. Cross-release target catalog, future timestamp checks and actual monthly receipt policy remain pending.

## Evidence

10/10 unittest methods passed in isolated assistant Linux scratch workspace; synthetic artifact bytes in two temporary directories on same filesystem (not real SQL/TAR/NAS). Tested source blob 54054ee4f24d5ee399cf4fbdf023394e72c8affa and test blob e6c4e40aee0173aab65fe81595265b42f712b4cb match exact GitHub readbacks. Not a live DEVELOPMENT/PRODUCTION or restore test.

## Next implementation

1. Classify the three reported non-InnoDB entries (including views, if present), identify DB/attachment writer boundaries and bind the current admitted target to a durable root-owned record. Reuse none of the historical original-target capture scripts; inspect them for reference only.
2. Implement reviewed quiesced capture with bounded writer drain/recovery, verified DB and attachment consistency, private staging, archive/SQL/config validation, durable local publish, exact deployment/key recovery metadata and explicit failure handling. Test on disposable recovery/DEVELOPMENT; no automatic disruptive maintenance.
3. Implement separately guarded temporary CIFS mount and unique publication, independent read-only remount/readback, local good-set preservation and failure receipts. Prove NAS ACL/encryption/durability and restore into isolated environment.
4. After first active-target capture and restore under separate approvals, test host timer and retention/monthly/failure alert policy. Proposed timer calendar: `*-*-* 02:00:00 Asia/Manila`, Persistent=true. No timer installed, no automatic deletion. Protect historical original and pre-upgrade checkpoints.

See docs/ccpc-project/PRODUCTION-OPERATIONS-RUNBOOK.md and current handoff for actual status.

## 2026-12-04 — local producer and real mixed-engine rehearsal

Owner explicitly approved one bounded PRODUCTION maintenance/capture/resume and NAS publication, subject to successful prior script tests. Not recurring interruption, installation, deletion or schema changes. Do not request the same approval again for the identical scope. The live adapter remains unimplemented and untested; do not execute the old cutover/start helpers.

capture_local.py commit 50c294cc6922a191f1cbc6018b3c745707993c66, blob 18bab99822dc80538a9cea14a0e7f34f67317405 implements a library-only local producer with real gzip and TAR files, exact manifest compatible with backup_set.verify, private unique partial directories, fsync and final rename, both config layers, explicit injected quiet guard and dump callback. Native command uses --lock-all-tables (not --single-transaction) with routines/events/triggers and sequences included by native tool, pending actual import evidence. Caller must enforce private umask, trusted source paths, exclusive lock, actual writer quiescence and bound runtime; producer alone does not establish these. No automatic failure resumption or cleanup. A partial folder is never eligible, even if it contains COMPLETE. Config bundle is a new format, not native Frappe restore input. Artifacts contain sensitive data; protect staging and NAS custody. Recovery metadata completeness and actual dump semantics need further tests.

9/9 tests PASS in actual assistant Linux scratch workspace (python3 -B -m unittest -v test_capture_local), exact source blob and original verifier 54054ee4f24d5ee399cf4fbdf023394e72c8affa verified with git hash-object, test blob 878ee49253dacf79129227f1301e7c8b0fb572b4 at commit 28a94b134280a72371910ee51af5dd30ceaec1f7. Synthetic SQL text, real gzip/TAR/config bytes, mocked dump failure, six quiet checks, late guard failure, unsafe link, private root, repeat run. Not a real MariaDB dump or stop/start test.

rehearse_mariadb.py commit 6b6a404e23dca410bc1f667159b44d5911e3a79d blob db7c8ec4fb329b52eb6f86b9c735507644f32c50 (exact readback, not yet executed or locally syntax-tested) is a disposable integration runner requiring the exact offline production recovery guest, DMI serial CCPC-PROD-REHEARSAL-20261202, loopback only, existing three service identities unchanged and exact pinned local MariaDB image. Two fresh network-none DB containers, synthetic secret and schema, InnoDB/MyISAM and sequence 41 -> 42, actual capture_local native dump -> import -> engine and sequence verification; removes only exact disposable containers after PASS. No existing database, NAS, production or DEV operations. First confirm pinned image available in isolated guest. Securely stage exact three modules and compile/test before executing; no blind retry on failure. Still need live target adapter, stop/start rehearsal and NAS publication/restore before first production operation.
