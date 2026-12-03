# CCPC release manager — offline prototype

Review branch only. The first component is a Python 3.8+ Linux standard-library offline manifest/archive checker (not the installed ccpc-release command). It cannot deploy, modify Docker, reach the network, read a live DB, approve a release or declare live readiness. Run as an ordinary user in an isolated workspace with trusted input paths; never sudo. Do not use production business data. Design: [release automation](../../docs/ccpc-project/PRODUCTION-RELEASE-AUTOMATION-DESIGN.md).

## Self-test

```bash
python3 -I -B scripts/release_manager/release_plan.py self-test
```

Four unittest methods with subcases covering three supported release classifications, 15 field mutations plus missing evidence, duplicate JSON keys, invalid JSON/nonfinite numbers, wrong manifest digest, archive content/size mismatch, symlink refusal and unconditional HOLD even for matching synthetic inputs. Synthetic input archive is four bytes, not a real OCI archive. Tested in isolated ChatGPT Linux workspace; no DEVELOPMENT or PRODUCTION runtime test.

## Offline plan

```bash
python3 -I -B scripts/release_manager/release_plan.py plan \
  --manifest /trusted/release.json --archive /trusted/image.tar.gz \
  --expected-manifest-sha256 <independently-reviewed-manifest-digest> \
  --expected-predecessor-sha256 <verified-active-target-manifest-digest>
```

Angle bracket placeholders are not literal shell arguments. The digest of the approved manifest must come from a separate trusted review channel, not be calculated from untrusted media and accepted as approval. The predecessor digest must ultimately come from a verified root-private active-target record; that record and live validation are pending. Inputs must be regular files, not symlinks. Parent-directory trust, archive custody, provenance, signatures and immutable staging need separate controls. A valid plan exits zero for offline checks only and prints deployment_readiness HOLD. A rejected input exits nonzero. Never use zero exit status as production approval.

Schema v1 is provisional, intentionally strict: unknown, duplicate or missing fields rejected. Root keys: schema (integer 1), release_id, predecessor_sha256, site (ccpcerp.local), sources, image, change, evidence. sources: frappe, erpnext, ccpcerp, deployment (exact 40-hex commits), overlay_sha256. image: platform (linux/amd64), index_digest, manifest_digest, config_digest (sha256: plus 64 lowercase hex), archive_sha256, archive_bytes (positive integer). change: class (app-only, schema-update, parallel-high-risk), migration_required, compatibility_proven, department_patch_integrated (strict booleans); app-only requires explicit compatibility and no migration, other classes conservatively require migration. The Department declaration is required for next applicable releases but does not prove the patch has been merged or tested. evidence: tests_sha256, image_review_sha256, recovery_review_sha256. All bare SHA-256 fields are lowercase 64-hex.

This checks syntax, externally supplied digest equality and actual archive bytes/size. It does not authenticate evidence, inspect OCI archive structure, confirm the Git commit objects or independently prove compatibility, schema changes or patch integration. Evidence digests and flags are declarations to be reviewed by future adapters. Schema is not yet the complete release contract (toolchain, base digest, expected invariants, approved scope, detailed evidence/approval binding still pending). No release ID is authorized by this code. Do not load an archive solely because the offline checker passed.

Next: active-target backup inspection Step 7A-01, trusted active-target manifest, consistent backup/restore and boot foundations; meanwhile extend the planner with reviewed OCI/provenance and evidence validators and isolated integration tests. No executable stage/deploy/admit commands yet. No automated CI workflow, paid API or server changes.
