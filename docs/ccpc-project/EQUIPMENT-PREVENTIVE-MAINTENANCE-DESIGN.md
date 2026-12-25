# CCPC Equipment Preventive Maintenance — proposed business development scope

Recorded 2026-12-25 from owner requirement: each equipment can have different maintenance tasks, each task with its own frequency. This is a proposed design and backlog item, not implemented functionality, actual maintenance instructions, or approval to modify a live environment.

## Existing foundation

Reviewed application review/intercompany-billing-phase3-2026-12-24 at cf03e734be2b307249a0a15bd85a088f3d7b9777. Equipment Registry already defines unique equipment number, company, department, section, criticality, active status, manufacturer, model, physical location and motor/equipment data. Equipment Asset Assignment links financial assets where applicable; equipment identity need not require a financial Asset. Work Request and Job Order already exist. Job Order links equipment, company/department, optional Work Request, asset assignment, priority, assignment, planned/actual times, labor hours, findings, verification/closure and maintains existing relationship and historical snapshot protections. Existing CCPC Equipment Maintenance Baseline report measures gross issued-stock value and recorded job activity, not full maintenance cost. Preserve existing source and financial guards; do not introduce another equipment master or parallel job-order system. Native ERPNext maintenance feature comparison is still pending; pinned native Asset Maintenance DocType lookup returned 404, not proof it does not exist.

## Proposed data model

- Maintenance task library: reusable task descriptions/instructions/checklists, trade, estimated duration, safety references, revision and optional parts estimates. No universal mandatory interval.
- Equipment Maintenance Plan: equipment link and independently identified task schedule rows (or normalized task records). Equipment-specific interval, start/anchor, last verified completion, next due date, lead time, priority, assignee/team, active status and schedule revision. Template application copies or explicitly references a revision; per-equipment overrides never silently propagate to other machines.
- Maintenance Occurrence: immutable task identity, scheduled occurrence key, planned due, actual completion, status, linked Job Order, schedule revision snapshot and audit history. Unique database key prevents duplicates on concurrent scheduler/manual runs. Allow grouped job orders for compatible tasks on same equipment when approved; track each occurrence and completion individually.
- Completion evidence: actual date/time, performer, checklist/results, notes, optional attachments, measurements and supervisor verification. Only verified completion advances that task; other tasks retain independent dates. Partial completion, cancellation, deferral, skipping and failed generation do not silently reset due dates.
- Future meter reading/production counters: distinct monotonic counter baseline, units, reset/replacement handling, reading source and validation. Condition trigger and shutdown windows separately defined. Do not infer measurements that are missing.

## Recurrence policy

First implementation: calendar interval in positive whole days/weeks/months/years; fixed anchor versus verified completion-based recurrence explicit per task. Define monthly end-of-month/leap-day behavior, Asia/Manila plant calendar, early/late completion, initial baseline, backlog and missed-occurrence policy before enabling scheduling. Keep original due date separate from authorized rescheduled date; retain reason/actor and overdue visibility. No future task dates invented from assumed past completion. Operating-hour, production, condition and shutdown triggers are intended extensibility and later phases, not first-version requirements. Examples of equipment intervals are illustrative only, require actual approved manufacturer/plant instructions.

## Operational flow

Equipment Registry -> approved individual PM task plans -> daily scheduler identifies upcoming/due occurrences -> one idempotent occurrence per task/cycle -> linked existing Job Order (draft/open as reviewed, preserve Work Request pathway) -> assigned maintenance performer -> checklist/evidence -> authorized supervisor verification -> history and next due calculation. Existing approved Withdrawal Slip/Material Issue links should capture parts consumed for same equipment/job, with frozen beneficiary and inventory/GL validation. Do not create stock issues, invoices, or reserve parts automatically merely because maintenance is due. Cost reporting must label actual versus estimated and gross versus reconciled; existing ledger/report limitations remain. No automatic approval or completion.

## Dashboard/report requirements

Upcoming, due today, overdue, assigned/in progress, completed and deferred tasks by equipment, company, department, section, criticality, trade/team and period. Calendar/week planner, per-equipment task history, maintenance compliance (clear denominator and on-time rule), backlog and workload estimates. Parts estimates versus actual issued/returned material cost, labor/downtime and outside services only where independently captured and reconciled. Internal reminders via ERPNext native mechanisms, subject to actual enabled scheduler and agreed notification recipients.

## Implementation order and acceptance

1. Review existing Work Request/Job Order, Equipment Registry, native ERPNext options and actual maintenance roles; agree recurrence rules and pilot scope.
2. Implement independent pure calendar recurrence rules with leap year, month-end, early/late completion and deferred-task tests.
3. Add task/plan/occurrence schema and indexes in an authorized app feature branch; migrations preserve existing equipment and job history; explicit permissions, company/department scope, active equipment checks.
4. Integrate idempotent generation and verified completion using existing Job Order; actual native MariaDB locking/replay/rollback tests; no repeated generation on scheduler restart or simultaneous manual run; inactive/decommissioned equipment hold; existing work request relationships remain valid.
5. Calendar/dashboard, task checklist, template copying and bulk import preview. Native named-user browser and scheduler tests.
6. Controlled DEVELOPMENT pilot using approved real equipment list and maintenance schedules; reconcile actual material cost via existing protected issue paths. No production deployment without separate approval.
7. Extend to operating hours, throughput, condition readings and shutdown coordination when actual data sources and policies are defined.

Decisions pending: whether to group several due tasks into one Job Order, completion verification roles, fixed versus completion-based defaults, backlog behavior, actual meter inputs, shift calendar, advance reminders, and who may edit plans. No new DocType, migration, application source, automation schedule or live data change is authorized by this design alone. Current Phase 3 hosted acceptance and DEVELOPMENT gate remain independent; plan business work alongside release tooling, rather than waiting for every optional infrastructure feature.
