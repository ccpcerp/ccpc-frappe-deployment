# Private Intercompany Billing acceptance — automated operator path

Owner requested less manual user switching. Phase 2 remains active. Preserve
previous hosted browser/native ledger coverage; do not rerun identical suites
just to replace manual login. Keep all actual data and configuration local.

## Stage A: consolidate actual authorization and Finance readiness

The existing actor inventory preflight remains available. New
ccpc_billing_private_acceptance.py invokes the actual frozen candidate API under
each relevant enabled user's in-process context, compares the explicit role
and dual Company grant expectations with actual API responses, tests denied
actors, missing grant context rejection, named distinct maker/checker and legacy
month refusal, checks actual invoice account/cost-center/party methods, inventories
source rows and nonstock recharge candidates, then verifies selected protected
table record fingerprints. No commits, password changes, grants or business
writes. The locking read APIs require regular transactions, rolled back after
each call. No actual HTTP session, browser login or CSRF coverage is claimed.
Stage A may report Finance HOLD; this is not an automatic financial approval.

Run only on a freshly recovered private isolated copy with actual current
user/company permission data and UI-only CCPC -> RMC configuration, exact
candidate, both scheduler flags held, no worker and empty queue. The Dec 26
stopped lab predates the recent purchaser grant changes; do not assume its
old configuration is current. Prepare a new private copy or a separately
reviewed refresh from the current development database and site configuration;
do not overwrite the previous lab or persistent site. Host launcher must verify
actual container IDs, internal network, separate volume/bind roots, no host
secret mounts/published ports, DB identity and exact candidate source. Supply
the independently verified CCPC_LAB_APP_HOSTNAME, CCPC_LAB_DB_HOSTNAME,
CCPC_LIVE_DB_HOSTNAME to the runner. No execution until launcher and recovery
copy are verified. Print counts and fixed results only; no private rows.

## Stage B: real synthetic lifecycle on the refreshed isolated copy

Reuse the accepted test_existing_site_upgrade and test_intercompany_full_browser
fixtures as reference; do not blindly import hosted-only scripts. First
validate actual signed mapping scope and approved recharge UOMs, choose distinct
authorized actors and a representative synthetic source in an unclaimed month.
Do not change actual user roles or fabricate production approvals. Create a
small isolated synthetic stock receipt and Withdrawal Slip with native workflow
and Moving Average issue, then run existing APIs for prepare, approve, paired
drafts, paired posting and full correction; check actual GL/Payment Ledger,
stock unchanged by billing, old record preservation and duplicate refusal.
A closed month is required for approval/invoice creation; use an approved
synthetic clock only in isolated fixture, not a live clock or validation change.
All posting switches and fixture changes must stay in isolated copy only.
Stage B runner, fixture validation, and runtime results are pending.

## Final acceptance

One short named-user UI demonstration after automated private results, using
existing permissions; do not ask owner to repeat every scripted action. Existing
stockroom login error is separate; preserve select-only User DocType permission
and diagnose the actual failing request before granting any access. No real
posting activation or production release without explicit financial policy,
current backups, review and separate approval. No new paid service or recurring
automation.
