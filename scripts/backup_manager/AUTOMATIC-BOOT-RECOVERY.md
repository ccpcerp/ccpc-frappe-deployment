# Automatic recovery after a power interruption — implementation checkpoint

2026-12-26. Owner requested unattended restoration of the already admitted production
service after relocating the server. This is Phase 4 preparation in parallel with
Phase 2 billing and Equipment Registry work. No live installation or restart
policy change is authorized by this request.

## Intended operator experience

1. Firmware AC Power Recovery = Power On (or verified appropriate last-state policy);
   UPS and Ethernet must recover, and stable LAN/DNS must be verified. No firmware
   change or remote power operation is included here.
2. Ubuntu boots, Docker is enabled, and a local systemd-managed recovery coordinator
   starts once. It does not require a PC, SSH, internet, GitHub or ChatGPT.
3. The coordinator uses the existing boot_review / runtime_binding / admission_review
   framework and the root-private current admitted target. Never discover a target
   by newest name, start all containers, pull an image, migrate, restore or switch
   databases at boot. Preserve the old environments and stopped workers/scheduler.
4. Keep Caddy/upstream ingress held until the exact data target is authenticated,
   MariaDB final server is ready and native event scheduler OFF with zero enabled
   events, Redis cache and queue respond, native site database authentication and
   application listeners pass, and enrolled direct frontend HTTP health passes.
5. Admit the same reviewed local route and verify HTTPS. Independent supervisor
   must withdraw ingress on failed or uncertain readiness or controller death.
   Record one durable boot attempt; do not blindly replay partial attempts.

## Reuse and concrete implementation

The current backup_manager branch already has boot_review.execute, durable journal
history, exact container/volume/epoch scope, public route and admission supervisor
libraries plus hosted Docker/systemd/SMB fixtures. Do not replace that framework
with unconditional restart=always, or reuse the pre-cutover one-shot startup helper.
The new boot_native_readiness.py implements the ready/assert_ready provider for
the existing coordinator; it runs bounded native Docker exec checks, validates
exact responses, checks identity before and after each attempt and checks actual
backend site authentication. It makes no starts/stops or configuration changes.
The independently authenticated guard and direct frontend provider must be wired
by the existing runtime binding; synthetic callbacks are not live authority.
A websocket TCP listener is only a readiness check, not an actual browser
WebSocket protocol test. A database readiness check is not a complete integrity
or restore test.

## Remaining concrete installation gates

- Recover the existing admitted production environment first using the approved
  manual incident procedure. Verify cold checkpoint and normal named-user access.
- Enroll the current exact container identities, immutable launch profile,
  volumes/device/filesystem, route, site config, database schema and runtime
  scopes in root-private state. Never copy passwords or private records to GitHub.
  Review the current real topology; do not assume a future dedicated sites LV
  migration already happened. Keep enrollment and release changes explicit.
- Wire the actual native provider, independently verified guard, startup
  adapter, shared maintenance lock, durable per-boot journal and independent
  admission supervisor together. Review existing incomplete maintenance/
  migration journals and writer exclusion. Fail closed if missing.
- Prepare the systemd installation only after adapter acceptance. Proposed
  ordering: network-online.target and docker.service before boot coordinator;
  root-private enrolled configuration and exact installed code; one bounded
  attempt per boot, Restart=no for the coordinator, explicit independent
  gate service controlling the existing upstream socket and Caddy admission.
  A failure must hold ingress, not start an older target. Do not independently
  enable the upstream socket to start before the gate. Ensure no dependency
  deadlock between coordinator and gate; actual systemd fixture and isolated
  reboot proof required. No unit file is yet approved for installation.
- Rehearse in an isolated guest with real restored DB and application image:
  normal shutdown/reboot, abrupt interruption, slow DB recovery, wrong target,
  stale frontend IP, Redis unavailable, damaged/missing enrollment, duplicate
  startup, interrupted backup or migration, and process death before/after
  admission. Verify data/attachment preservation, queue state, local/HTTPS
  named-user access, no background activation, and no old-target fallback.
- Review current active-target backup and independent recovery custody. Preserve
  the Dec 26 cold capture (checksums verified, not independently restored).
  Obtain separate installation and controlled live reboot approval. Confirm
  actual firmware recovery in a planned safe test; do not unplug production.
  Record measured recovery time and failure behavior.

No live installation, service start, backup deletion, automatic migration,
scheduler/worker activation or ongoing paid/AI automation. The boot logic will
operate locally once accepted and installed. This is an implementation checkpoint,
not operational acceptance.
