# Equipment rehearsal lock correction — source-only delta

Source commit `85e762575b41ed5f4e28effed4f26fadcdd99b97`. Both [equipment integration](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/53252778889) and [background regression](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/53252778884) SUCCESS. Exact embedded-lock contract regression passed. No production or private operational recovery acceptance.

Retain the original 15-file archive unchanged (inner SHA256 `7daf2d0017bd1749d0602e94642848c5f6a47f3b5e7d5104dc03828969abfdfd`). This correction replaces one source file for review and adds one dependency, leaving 14 original sources unchanged. Effective reviewed source inventory: 16 files.

| Source | Git blob | Bytes |
| --- | --- | ---: |
| scripts/backup_manager/equipment_activation_execute.py | b2b7191e0edf9341eb44b2ae6b857b508450e0f1 | 36823 |
| scripts/backup_manager/hold_resume.py | bab7bbe40068a20744371a812e24b818f34cb6ac | 9547 |

Historical embedded backup bundle and all its pins remain unchanged. Explicit recovery modes authenticate the separately pinned descriptor-returning lock helper. The packaging workflow reads exact source only and verifies the ZIP without executing packaged code. No private data or authorization receipts. Preserve base archive and use a separate delta staging directory. This does not provide a guest-specific operational adapter or approved production import runner. The previously blocked import orchestration remains blocked; no bypass. No production changes.

Packaging result and exact archive digests pending.
