# Intercompany billing — private technical acceptance, 2026-12-28

## Accepted scope

Phase 2, full unpaid PHP zero-tax billing-only correction of one synthetic cross-company material issue, on a private isolated copy of DEVELOPMENT with actual copied permissions and representative existing records. The operator provided sanitized terminal receipts; ChatGPT did not connect directly to the private database. No production authorization or actual business tax approval follows from these results.

- Application candidate: `502e017371ac51e924649388861c3fc6cf15e94c`, branch `fix/intercompany-correction-scoped-mapping-2026-12-28`. Exactly one file differs from the frozen DEVELOPMENT candidate `cf03e734be2b307249a0a15bd85a088f3d7b9777`.
- Hosted integration: [run 52249654685](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/52249654685), job 161577713083, successful; exact candidate, scoped permissions, native correction draft and posting, concurrency, browser/HTTP, independent control.
- Private B3 retry: `41eab5cc5ef57141ceb045b4e10ad9c8ef892fc8`, runner blob `a27b13f12ced8fb5b0472b449959ddc3ecb24ffc`. Operator output ends in PRIVATE STAGE B3: PASS. Preserve original failed B3 attempt, original baseline and retry baseline/log/state in private custody.

## Reconciliation

| Stage | Verified result |
|---|---|
| A | 20 authorization cases; named-user scope, role separation and company grants |
| B1 | Native receipt 10 units at PHP125; issue 2 units/PHP250; remaining 8 units/PHP1000; unique monthly batch |
| B2 | Independent approval; original pair submitted; four GL and two PLE rows; PHP250 receivable/payable each; atomic second-invoice failure and duplicate refusal |
| B2 history | 2188 original protected rows + 41 synthetic additions = 2229; zero original deletions; only native issuer monthly-sales summary changed |
| B3 | Exact old baseline, clean reviewed private candidate, independent correction request/approval, second-draft and second-submit failure rollback, one submitted credit/debit pair, four reversing GL/two negative PLE, zero original outstanding, duplicate refusal |
| B3 history | All 2229 pre-B3 protected rows retained, exactly 11 added per verified runner (one request, two notes, two child rows, four GL, two PLE); expected 2240 protected rows derived from the assertions, not separately printed as a count. Only permitted invoice outstanding/status/metadata and native issuer monthly-sales summary fields may change. Stock and prior ledgers unchanged. |
| Permissions | Eight native invoice read/create/write/submit checks denied; both ordinary mappers denied; permission settings remain identical. |
| Commit | B3 runner committed only after precommit checks and compared committed snapshot/permissions, wrote completion state and host PASS receipt. |

## Release boundaries

Technical private acceptance of the tested scenario is complete. Do not repeat the original receipt, issue, billing, correction, restore or failed attempts. No live DEVELOPMENT deployment of the one-file correction, merge, PRODUCTION deployment, real invoice or role grant has been authorized by this receipt. All actual billing activation switches remain out of scope. Real month-end approval was simulated at service level; real-calendar acceptance, authorized live dual-Company stockroom grants, approved recharge items per UOM, signed/effective scope and Finance tax policy remain explicit business gates. Paid/partial correction, physical return and rebilling are not accepted by this scenario. Hosted browser evidence is synthetic, not actual named-user private HTTP login. Do not claim the entire project or unrestricted accounting is production ready.

## Next independently releasable business priority

Existing draft [PR 48](https://github.com/ccpcerp/ccpcerp/pull/48) exact head `e7882b2f80e55b8b94bc6edfb13ed0381a335a90` remains open and unmerged, base `8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2`. Three commits/six files add Equipment Registry System Manager import metadata/reconciliation and native Department dimension repair without intercompany billing changes. Prior evidence: actual private full batch 111/111 and 1998/1998 field matches, six failure/retry cases, 17 retained DEVELOPMENT records and existing-site combined candidate acceptance (PR body). No production equipment collisions or current source identity verified by this billing test. Next review independently scoped production admission and current private import manifest/specification disposition, fresh backup/independent restore, actual existing metadata and collision classification, then separately authorized deployment/import. No equipment release action yet. Preventive maintenance is separate. Phase 4 automatic boot remains parallel, not installed.
