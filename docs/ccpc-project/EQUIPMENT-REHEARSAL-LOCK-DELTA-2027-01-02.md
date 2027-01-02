# Equipment rehearsal lock correction — source-only delta

Source commit `85e762575b41ed5f4e28effed4f26fadcdd99b97`. Both [equipment integration](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/53252778889) and [background regression](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/53252778884) SUCCESS. Exact embedded-lock contract regression passed. No production or private operational recovery acceptance.

Retain the original 15-file archive unchanged (inner SHA256 `7daf2d0017bd1749d0602e94642848c5f6a47f3b5e7d5104dc03828969abfdfd`). This correction replaces one source file for review and adds one dependency, leaving 14 original sources unchanged. Effective reviewed source inventory: 16 files.

| Source | Git blob | Bytes |
| --- | --- | ---: |
| scripts/backup_manager/equipment_activation_execute.py | b2b7191e0edf9341eb44b2ae6b857b508450e0f1 | 36823 |
| scripts/backup_manager/hold_resume.py | bab7bbe40068a20744371a812e24b818f34cb6ac | 9547 |

Historical embedded backup bundle and all its pins remain unchanged. Explicit recovery modes authenticate the separately pinned descriptor-returning lock helper. The packaging workflow reads exact source only and verifies the ZIP without executing packaged code. No private data or authorization receipts. Preserve base archive and use a separate delta staging directory. This does not provide a guest-specific operational adapter or approved production import runner. The previously blocked import orchestration remains blocked; no bypass. No production changes.

Packaging SUCCESS, job 164917617821. PASS: Two exact reviewed source files and source-only delta readback; ARCHIVE SHA256: 3998819a3e5aa9cd973631354a7fda5768f357eab70c8bf7b2f4ec4c4442c06e; ARCHIVE BYTES: 15352. Artifact 18447972059, 15277 bytes outer digest sha256:c7c43f3b859987f2d2ae662a02dffc8854866d91ca93d4559910cb4167262a82, expires 2027-01-05T05:26:13Z. Download https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/53254026077/artifacts/18447972059. No guest transfer yet.
