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


## December 30 continuation — business release readiness while server access is unavailable

The owner directed resumption of GitHub-side billing development while the independently scoped Equipment Registry production activation/import waits for December 31. Retain all accepted A/B1/B2/B3 receipts. No live server operation, financial posting, source switch, merge, or actual production activation is implied.

Rechecked hosted run 52249654685 (job success) and branch comparison: `fix/intercompany-correction-scoped-mapping-2026-12-28` is one commit ahead of frozen DEVELOPMENT `cf03e734be2b307249a0a15bd85a088f3d7b9777`, only `ccpcerp/ccpc_erp/intercompany_correction_drafts.py` changed (90 additions, 5 deletions). Preserve exact accepted candidate `502e017371ac51e924649388861c3fc6cf15e94c`. Compared with Equipment PR48 head `e7882b2f80e55b8b94bc6edfb13ed0381a335a90`, the billing branch is 91 commits ahead, zero behind, with 40 changed files including return workflows, billing DocTypes, page, stock integration and hooks. This is a separate application release, not a one-file upgrade from PRODUCTION; do not deploy or merge it with the Equipment release by default.

### Proposed first live scope, subject to Finance and owner approval

Historical D4 readiness (Dec26) found all 12 directional internal-party/account mappings pass; only CCPC↔RMC had dual-Company billing-role grants, and CCPC→RMC was the strongest proposed first direction. Dec28 actual copied-data preflight found one named Stockroom user, zero dual-Company Stockroom review actors, four preparation actors, one effective signed Expense group, two signed effective Center Departments, six requesting leaf Departments, 19 explicit Moving Average source Items, zero matching recharge UOMs and eight issuer leaf warehouses. These are historical DEVELOPMENT/copy observations, not current PRODUCTION facts. Do not widen permission or configure all company pairs to make a test pass.

| Required gate | Evidence before live enablement |
| --- | --- |
| Direction | Owner/Finance chooses CCPC issuing → RMC requesting or another explicitly reviewed direction; reverse direction is separate. |
| Tax | Finance confirms actual invoice tax treatment and any withholding or other required adjustments. The candidate asserts zero tax and no advances/payments/discount adjustments in its bounded scenario. If actual treatment differs, develop and test the required native tax workflow before any live posting; never disable a legitimate tax rule to fit the candidate. |
| Valuation | Source stock issue at recorded Moving Average issue value, verified signed/effective issuer expense and Department-only center mapping, exact frozen source evidence, not today's rate. |
| Stockroom | Authorized named Stockroom actor with explicit both-company grants, independent requesting/issuing workflow actors and eligible departments/warehouse. Previously missing; use least scope, not blanket company access. |
| Billing roles | Distinct enabled named preparer and Finance checker, explicit roles and both-Company grants, no ordinary invoice permission bypass or stockroom/billing role conflict. Reconfirm on actual target. |
| Recharge masters | Finance-approved enabled nonstock item(s) and matching stock UOM. For multiple UOMs, explicit mapping to distinct recharge items. Existing test-UOM candidates not approved for live use. |
| Month close | Use actual ended billing month and signed period evidence; no server-clock changes. December 2026 cannot be independently approved until the actual site date is after December 31. A closed calendar month alone does not establish eligible unclaimed sources or accounting period readiness. |
| Historical October batch | Existing CCPC→RMC approved legacy batch with both invoice links and no new digest remains excluded. Inspect actual invoice/GL/PLE/source claim state separately, no retrofitted approvals, deletion or rebilling. |
| Release | Review exact full diff from current admitted production source, unique-index collision and schema prerequisites, recovery checkpoint, isolated existing-site upgrade evidence, separately approve deployment and narrowly scoped live activation. |

### Source review: independent configuration gates

At the accepted candidate, review pairs are separate for the issue path, monthly batch, independent approval, invoice draft and posting, correction request/draft/posting, and Desk UI. Exact keys verified in source:

- `ccpc_intercompany_issue_review_pairs`
- `ccpc_intercompany_batch_review_pairs`
- `ccpc_intercompany_approval_review_pairs`
- `ccpc_intercompany_invoice_draft_review_pairs`
- `ccpc_intercompany_invoice_post_review_pairs`
- `ccpc_intercompany_correction_review_pairs`
- `ccpc_intercompany_correction_draft_review_pairs`
- `ccpc_intercompany_correction_post_review_pairs`
- `ccpc_intercompany_ui_review_pairs`

Each is default-deny absent an explicitly matching directed pair, as checked in the corresponding service; UI visibility alone is not write authority. Recharge settings `ccpc_intercompany_recharge_review_item` and `ccpc_intercompany_recharge_review_items_by_uom` are mutually exclusive when using the UOM mapping; every source UOM must be covered, with distinct items for distinct UOMs. This is a source reference, not an activation configuration or operator command. Do not turn on keys before actual acceptance and separate authorization.

### Next decision

The release-critical question that can be resolved without server access is the intended Finance tax/withholding treatment for the first real intercompany material recharge. Do not assume a zero-tax policy from synthetic tests, PHP currency or the relationship between companies. Keep the Equipment release untouched. If actual policy fits the accepted scope, proceed to current live read-only readiness and candidate release review when access returns. If it does not, implement/test only the missing financial behavior against that approved policy using synthetic hosted data before live enablement. No further repeat of accepted synthetic scenarios merely to increase test counts.


### December 30 owner-reported billing practice

Owner reports all four companies have common ownership and normally do not add tax or VAT to intercompany charges. Retain the already tested no-added-tax actual-cost recharge as the provisional development scope; no new tax calculation feature or repeat of accepted billing tests solely for this statement. This is a report of current practice, not a determination of statutory VAT exemption, zero-rating, withholding treatment, or formal Finance signoff. Common ownership does not by itself establish VAT exemption for separate entities; confirm treatment of the actual transaction, registration and relevant accounting documentation with Finance before live posting (see [RA 11976, amended NIRC section 106](https://lawphil.net/statutes/repacts/ra2024/ra_11976_2024.html)). Do not override legitimate native tax settings to achieve a zero-tax result. Existing production flags remain disabled; actual markup/withholding arrangements and legal classification not independently verified. Continue release readiness, particularly authorized dual-Company Stockroom access, approved recharge UOM masters, closed-month and effective mapping evidence, with exact live validation when server access returns. Equipment release remains independent.


### December 30 — focused offline readiness evaluator

Added `scripts/development/operator/ccpc_billing_readiness.py` (commit c758264ecbdccb2345c68766d7235ac50d7c2bd9, blob be528dcfc5157b96eb14dc0324bbcb33e1090960) and 13 synthetic test methods (55f93ce2a1ffe56f5ea58afd70b2a3f76dd61af3, blob fa83a22053e323523e0ebd314d05ef3e907de0cb). Exact workflow push afdc89bb4b96c335891e667daad10e75164397b7: [run 52755020754](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/52755020754), job 163281294016 completed success. Syntax and synthetic expectations only; no actual target inventory or database exercised.

The pure evaluator receives locally and independently collected exact Company, enabled named System User, explicit role, general both-company grant, intended source Item/UOM, native Item flags, externally approved recharge selection and checker's effective Item-read evidence. It reports counts and per-UOM missing/invalid selections, distinct maker/checker possibilities, and explicit inventory-only readiness. Conflicting stockroom/billing roles are excluded conservatively. It never selects a recharge Item on behalf of Finance, creates grants, changes configuration, connects to Frappe or authorizes live release; even a fully passing inventory returns live_release_authorized=False. Keep all actual inventories private; hosted CI uses invented records only. This is not a live inventory collector; the previous Stage B private-lab runner is not suitable for live use. The next action is a reviewed local read-only collection procedure for the exact admitted DEVELOPMENT target after Equipment production work, not rerunning the completed financial lifecycle. Confirm source eligibility, signed mappings, native permissions, party/account defaults, stock, workflow, actual tax/withholding and month-close separately. No changes to accepted application candidates or live environments.


### December 30 — read-only inventory collection adapter

Added `scripts/development/operator/ccpc_billing_readiness_collect.py` (5783a7de0c67752688ab558a7c7604d96bcbd367, blob c9a2de5daeabd17adead62ed17ee0b38bb97b0d2) and nine synthetic adapter test methods (a684a2922e1517da7203333ab9119357b6402d0d, blob 72fc3ebcfe59845c043e8c658d470b99e8b834ad). Workflow commit 55ae61a967c018d42b4899f8be98786d3d9811ae (blob ecd68779912dfc99d1a5f4f7cfaaae22ebb579be): [run 52761162408](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/52761162408) completed success. Test scope is synthetic read-adapter contracts and previous evaluator/runner tests, not actual Frappe or MariaDB integration.

The adapter takes an independently admitted local read-only DB snapshot, exact expected database/server identity, explicitly chosen source Item codes, Finance-approved recharge selection by UOM, and a definitive native effective Item-read checker for each eligible named Finance user. It checks identity before and after collection, uses parameterized SELECTs, requires explicit Moving Average stock sources (does not infer default valuation), inventories matching recharge masters and relevant explicit roles/general Company permissions, and returns only readiness counts/UOM coverage, never raw user or Item identities or live release authorization. It does not establish the connection or snapshot, prove host/site identity, implement the native permission callback, grant permissions, post or write business data, or serve as a standalone executable. No real inventory exported. Next review actual admitted DEVELOPMENT integration of read-only snapshot and fresh native explicit-user permission check, then validate locally with a limited approved source list. Other business and release gates remain. Do not repeat accepted invoice/correction lifecycle or change either application candidate. Equipment activation/import remains first live priority.


### December 30 — native Frappe readiness permission bridge

Added `scripts/development/operator/ccpc_billing_readiness_native.py` (initial d1d0e53ec3c5103cfbc1135f42f9d3d126a8488c; actual local DB identity correction 090187f8260c50015ea5c6f02aa861b8643deeaa, blob 860a98986292ba2a64142fea58789388b0ee4550) and eleven synthetic bridge test methods (0f5498ad63e2ab17c97d7215facbfb2178968e5a, blob 65e391fe723c4f6b75f88d9550c933da7254e889). Exact workflow commit 04ed8dc129bd56552de53e0d0899ed61c98836ec (blob 0d66dc37c50e1e03bc78b75abfb39cdbe7d371f2), [run 52763298162](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/52763298162) completed success. This is synthetic contract coverage, not actual native runtime acceptance.

Reviewed pinned Frappe source 988e54f3c4c291e2077a83809663f123731abe76: explicit user supported by has_permission, document-level permission and share checks, bool return; Frappe DB and session are LocalProxy objects, so bridge checks underlying frappe.local.db identity instead of proxy identity. The bridge loads the exact Item document, refuses ignore_permissions flags and privileged pseudo-users, uses native explicit-user read checks without changing session or overriding sharing, and verifies site/connection/session remain unchanged. It attaches an explicit permission_freshness_verified_by_bridge=False label because native role and User Permission reads can use cached data and may populate caches. No global cache invalidation. The bridge consumes an already admitted read-only consistent snapshot; it neither opens a transaction nor provides a live entrypoint. The caller must independently establish correct target, transaction ownership and permission/cache freshness, with no concurrent permission/config edits. A positive observation does not authorize a release. Next validate the bridge against actual isolated native Frappe/MariaDB permissions and review release compatibility, then consolidate the admitted local DEVELOPMENT procedure. Do not repeat accepted transaction lifecycle without a new defect. Equipment candidate and billing candidate remain unchanged.


### December 30 — focused actual native readiness integration initiated

Added hosted-only `scripts/background_manager/ci-runtime/test_billing_readiness_native.py` (d28ed38bc6dfede119c342d700a8f4a605ff5afc, blob 9672ea8a0e0d52c736d9da78b4c4fe1605897e86). Existing verified cross-run baseline consumer receives a focused readiness mode (c6547a1a3cff6542d52f575ce30bacec34884d1e, blob caf111c76eb0b3dcb4a93c8a672b75be51f72049); existing workflow push mode selects exact accepted billing app 502e017371ac51e924649388861c3fc6cf15e94c (aa07bccfc77699ef32269ba021a7fcaba8989c28, blob 0486624e10c2728fbf38d488b0bf597b4446873f). Verified readbacks and branch head. Reusable fallback path retains its existing pin and behavior. Existing approved fallback artifact 17485544172 at 3b24c3e4a3c6bdd75d9c40ae32bb8af57bb4bfd7 was confirmed unexpired (2027-01-20T22:14:51Z); actual selected artifact remains to be verified in run logs.

[Run 52765003411](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/52765003411) observed in progress for exact workflow commit; native results NOT accepted yet. The proposed focused test installs the exact app only on the disposable reconstructed seed, uses synthetic Companies, Items and users with native role/Company grants, and calls the actual bridge in repeatable-read read-only consistent snapshots. Expected markers cover positive observation, unapproved recharge refusal, native Item User Permission denial and revoked Stockroom Company grant, protected-record comparisons, zero financial/stock transactions and unchanged independent database. Fixture grants and cache invalidation are restricted to synthetic hosted records. The hosted run retains the baseline runtime probe but skips the repeated invoice/return lifecycle. It does not establish real site permission freshness, validate local deployment admission or authorize live release. Next inspect exact run result and markers; correct any fixture/integration failures before further release work. No live server or application candidate changed.


### December 30 — native readiness fixture correction; retry underway

Run 52765003411/job 163315081060 completed failure. Logs verified selected baseline run 50909670612/artifact 17485544172, two independent MariaDB restores with exact record digests and protected empty tables (55.2 seconds), native Frappe account/HTTP/Redis job probe and unchanged independent control at that stage, and exact app provisioning. Hosted-only readiness fixture failed during native Company creation before readiness bridge invocation: `frappe.exceptions.LinkValidationError: Could not find Warehouse Type: Transit` in ERPNext Company.create_default_warehouses. No native readiness result or final isolation acceptance from this run. The original billing financial lifecycle acceptance is unaffected.

Reviewed exact ERPNext 4048fb70e14d1843956fcdabb7c3cca75a1cbcdd setup wizard get_preset_records and previously accepted test_historical_dev_upgrade.py fixture. Corrected hosted test_billing_readiness_native.py to initialize missing standard Warehouse Type and Stock Entry Type presets using native document insertion in the disposable seed only, with explicit Transit assertion before creating Companies (28c9de6a10995d39d7925c2379dd9c1d0122b6b3/blob 2c2bd64959e3d7c1813d0a4890cf440da32e78e1). Workflow now triggers on focused fixture changes and labels the actual review modes accurately (ccd3c334b1984b981e4f24fd13430c221dfd32e8/blob 2434f0122a741f28cb651a6facacf93e43ee3503); both exact readbacks verified. [Retry 52767365202](https://github.com/ccpcerp/ccpc-frappe-deployment/actions/runs/52767365202) observed in progress. No permission check or financial acceptance weakened, no app candidate changes, no live operations. Next inspect actual retry markers, then address any remaining native fixture or bridge defects and proceed to release compatibility.
