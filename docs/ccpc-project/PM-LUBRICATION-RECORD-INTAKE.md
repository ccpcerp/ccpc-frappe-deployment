# Lubrication Management — private source-record intake and admission

Status: proposed intake procedure, 2027-01-01. No actual plant source record has been received or imported. Existing workbook format is not known; do not ask plant personnel to retype it into a new format merely for ERP intake. Application candidate d8fb168d0cea5f48e7deb1eb0d947f14bc040487; hosted existing-site migration accepted at run 53096840764 from billing base 502e017371ac51e924649388861c3fc6cf15e94c; actual site admission and private rehearsal pending. See PM-DEVELOPMENT-RELEASE-GATES.md. GitHub retains this generic procedure only, not real plant data.

## 1. Original records first

Obtain the existing lubrication workbook, report or other approved record privately. Preserve the original unmodified file and record its checksum/version and review date locally. Identify the source columns, sheet names, units, equipment references and whether amounts are per point, per servicing group or equipment totals. Source rows may be combined or split only with documented approval. Review a small representative sample across all three categories before implementing an actual importer. Keep actual records, file hashes identifying private records, user accounts and exception details out of hosted CI and GitHub.

## 2. Reviewed staging mapping

This is a logical mapping, not a mandated Excel layout. Source fields that already exist should be mapped rather than re-encoded.

| Logical field | Mapping rule |
| --- | --- |
| Source reference | Trace to approved workbook/sheet/row or instruction; retain in private intake manifest and schedule instruction_reference |
| Company / Department / Section | Derive from the exact active Equipment Registry record and reconcile with source; no implicit cross-plant match |
| Equipment | Exact registered equipment identity; preserve leading zeros and punctuation; aliases need explicit verified mapping |
| Category | Greasing, Change Oil, or Motor Greasing; no inferred category from equipment description |
| Maintenance point / servicing group | One approved group if all points are serviced together; separate groups only for genuinely independent servicing |
| Quantity basis | Source-approved group total or single-task amount; never multiply a group total by number of bearings or assume a per-point distribution |
| Required lubricant | Exact enabled Item or approved specification; no guessed grades, substitutions or conversion between grease shots and mass |
| Required quantity / UOM | Positive approved quantity and exact existing ERPNext UOM; preserve source precision and flag amounts outside current candidate three-decimal/range limit |
| Task / instruction | Approved maintenance instruction and source-record reference; no fabricated procedure |
| Frequency | Approved numeric interval and Days, Weeks, Months or Years |
| Recurrence mode | Fixed Anchor or Completion Based, explicitly reviewed; no assumption that a monthly date and 30-day interval are interchangeable |
| Initial due date | Explicit verified opening due date, including overdue work if applicable; no artificial date reset |
| Earliest allowed actual completion | Explicit approved date, no later than opening due date |
| Historical last completion | Keep as evidence in the private mapping if available; existing setup does not import historical completions. Do not create a false ERP completion, attribute an old action to the current encoder, or silently change the first due date |

## 3. Private dry-run gates

Before any write, use the actual admitted site's read-only inventory of exact Equipment Registry records, leaf Departments and Sections, Companies, UOM, enabled Item records and existing PM schedules/occurrences. No live cache invalidation or broad migration. Verify the current application pin and independently approved role and scope. The intake report should show source rows accounted for, proposed grouped schedules per Company/Department/category, unmapped or inactive equipment, incompatible scope, missing quantities/units/instructions/intervals/dates, duplicate normalized schedule identities, existing schedules (exact candidate or conflict), source totals versus proposed quantities by exact lubricant and UOM, and no unapproved unit conversion. Do not silently truncate or omit an unresolved row. Treat a grouped total as a total, not as a value per point; check overlapping aggregate and component tasks with source owner. A passing dry-run is not write authorization.

No new bulk-write endpoint or direct SQL import is approved by this procedure. Once actual format is understood, implement reviewed mapping and preflight using the existing PM state rules and native create_schedule service, with named planner, exact scope, complete transaction/retry/duplicate handling, private audit manifest, and independent post-write verification. Current setup endpoint creates one schedule and does not edit existing ones. Do not use a loop of unreviewed POSTs to approximate atomic bulk import. Existing schedules must not be overwritten or silently duplicated. No generated completion history or stock/accounting transactions from schedule intake.

## 4. Activation and personnel

Initial pilot requires separately approved Company/Department and named Maintenance Supervisor and Lubrication Personnel, explicit generic Company/Department permissions and native Equipment Registry read. Migration only creates role definition and Page; it does not assign a role or native equipment read permission. Verify native read-only access without widening existing roles; do not grant administrator privileges to lubricators. Both strict boolean ccpc_pm_review_enabled and exact Company/Department ccpc_pm_ui_review_scopes are required. Do not enable until actual site migration, backups/recovery, source intake and role review accepted. Existing billing flags are independent and remain unchanged. No production approval inferred.

The lubricator prints one departmental/category report, completes actual work, gets paper supervisor signature, records only completed equipment or independent tasks with actual dates, and verifies remaining due list. No electronic supervisor approval step. Required quantity is not actual usage; actual-use entry/import is separately reviewed. Physical print sample should cover many-point equipment, mixed lubricant/UOM, overdue carryover, incomplete work and page breaks. Reconcile one pilot report with private source and actual equipment before scaling. No plant data in GitHub.
