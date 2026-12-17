# CCPC ERPNext project documentation

This directory preserves CCPC-specific ERPNext deployment and DEVELOPMENT engineering records. **The current workflow decision was updated 2026-10-12; older P20 automation plans below are historical, not the current priority.** This documentation is not authority to change code, restart services, deploy, or modify PRODUCTION.

## Start here

- **[GitHub-first development workflow](GITHUB-FIRST-DEVELOPMENT-WORKFLOW.md) — permanent development rules.** Start every new thread here; keep PRODUCTION separate.
- **[CURRENT-HANDOFF-5.md](CURRENT-HANDOFF-5.md) — ACTIVE compact rolling GitHub checkpoint (2026-11-22).** Read after the workflow for the active four-phase dashboard, verified checkpoints, dependencies and next action. Owner-approved single-thread phase switching: Phase 2 business operations is the initial default; "Continue Phase N" selects a phase, and "Continue" resumes the recorded selection.
- [CURRENT-HANDOFF-3.md](CURRENT-HANDOFF-3.md) — preserved earlier checkpoint (now oversized), historical. Do not append new milestones.
- [CURRENT-HANDOFF-4.md](CURRENT-HANDOFF-4.md) — preserved earlier continuation, historical; not the current handoff.
- [CURRENT-HANDOFF-2.md](CURRENT-HANDOFF-2.md) — preserved previous checkpoint, now historical. It became oversized; do not keep appending milestone logs there.
- [CURRENT-HANDOFF.md](CURRENT-HANDOFF.md) — historical comprehensive handoff (~1.3 MB), **preserved as archive/reference**, not the active file to append to. Consult only for historical details.
- [Build #34 12/12 acceptance evidence](CURRENT-HANDOFF-CI34-ACCEPTANCE-2026-10-29.md) — tested Finance→Withdrawal→paired *draft* SI/PI source, no production acceptance.
- [P20 conversation handoff](P20-HANDOFF-2026-10-10.md) — historical continuity log; newer GitHub-first section supersedes its P20A next-step proposals.
- [Project context](ccpc-project-context.md) — architecture, boundaries, and known issues.
- [Docker DEVELOPMENT / PRODUCTION architecture](DOCKER-DEV-PROD-ARCHITECTURE.md) — verified separation, volumes, ports, backup dependencies, and safe change boundaries.
- [Roadmap](roadmap.md) — historical plans and current priority overrides; cancelled Codex automation is not active.
- [Changelog](changelog.md) — milestone history.
- **[Production release automation design](PRODUCTION-RELEASE-AUTOMATION-DESIGN.md)** — proposed repeatable release manager; fewer manual steps, immutable staging and separate admission, implementation pending.
- **[Production operations runbook](PRODUCTION-OPERATIONS-RUNBOOK.md)** — current active-target operating reference, backup/retention design, outage and disaster recovery, pending implementation gates.
- **[Production update runbook](PRODUCTION-UPDATE-RUNBOOK.md)** — reusable release preparation, staging, rehearsal, cutover and rollback gates; Phase 1 completed, future releases require fresh review.
- [Phase 1 execution record](PHASE1-FINAL-EXECUTION-2026-12-03.md) — historical one-shot deployment procedure; do not rerun after admission.
- [Legacy operations manual](operations.md) — historical reference; use current Production Operations Runbook for live procedures.
- [Deployment framework](framework.md) and [Recovery guide](recovery.md) — historical reference; current active-target procedures supersede legacy commands.

GitHub [Issue #22](https://github.com/ccpcerp/ccpc-frappe-deployment/issues/22) contains the first verified controlled engineering-report submission. Automated GitHub publishing and AI review remained **disabled** at this checkpoint; the temporary token was revoked and removed.

## Phase navigation

Use [the active phase dashboard](CURRENT-HANDOFF-5.md#active-phase-dashboard--owner-approved-single-thread-navigation) to resume one of the four workstreams. The current [workflow rules](GITHUB-FIRST-DEVELOPMENT-WORKFLOW.md#single-conversation-phase-switching--owner-approved-2026-12-10) define phase scope and switching behavior. Detailed runbooks and PRs retain evidence; do not create competing handoffs. Selection never authorizes live changes or bypasses safety dependencies.

## Updating these files

Update after significant verified milestones, distinguishing observations from plans. Never commit credentials, production data, private business records, or raw logs.

These Git-tracked files **do not automatically replace** ChatGPT Project Source attachments. Synchronize those separately if needed and verify.
