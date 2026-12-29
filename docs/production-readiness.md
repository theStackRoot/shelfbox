# Production readiness

Shelfbox is designed for one trusted owner on one Linux host with normal-user Docker access, or local use on macOS with Docker Desktop. This checklist covers the operational controls expected before exposing a deployment beyond loopback and when maintaining it over time.

## Host and isolation

- Use a supported Linux `amd64`/`arm64` host or macOS Docker Desktop from [support-matrix.md](support-matrix.md); remote profiles target Linux hosts.
- Bootstrap from a published release with `get.sh` or verify a release archive manually; both checksum verification and optional provenance checks apply before extraction.
- Keep Docker Engine, the Compose plugin, the host kernel, and security updates current through the host's own package process; Shelfbox does not install host packages or a root service.
- Run Shelfbox as the owning user. Docker access is root-equivalent; limit membership in the `docker` group and the Docker socket.
- Keep one project directory and one Hermes gateway per named `/opt/data` volume. Never start a second gateway or restore while another gateway mounts the volume.
- Keep `.env`, `backups/`, `.shelbox/`, `hooks/`, diagnostics archives, and the Hermes data volume owner-only.

## Network and authentication

- Keep the default loopback Webapp bind and use SSH port forwarding for local remote access.
- For non-loopback access, require `self-hosted` OIDC or `nous` Portal OAuth and the Caddy HTTPS or Tailscale Serve profile. Basic auth is local-only.
- Restrict the OIDC application at the identity provider to the owner account. Treat any additional allowed IdP account as an owner.
- Never publish Hermes ports `9120` or `8642`, enable Tailscale Funnel, or configure wildcard trusted proxies. Only the bounded edge subnet may be listed in `dashboard.trusted_proxies`.
- Verify `./shelfbox doctor` reports no failed checks after any remote-profile, provider, or TLS change.

## Backups and recovery

- Schedule `./shelfbox backup` from your own user account, for example with a user-level systemd timer or cron entry described in [backup-and-recovery.md](backup-and-recovery.md).
- Keep encrypted offsite copies of backups and a copy of `.env`; backups contain unencrypted Hermes credentials and user data. Keep encryption keys outside the host and outside the backup archive.
- Run restore drills on a clean host using the documented new-host recovery flow. A backup that has never been restored is not a recovery plan.
- Confirm `./shelfbox doctor` reports a recent backup and a valid checksum sidecar. Backup, restore, and Hermes image updates refuse to stop the service when less than 2 GiB of disk space remains.
- Pre-update and pre-restore safety archives keep the newest three per kind; keep any archive named in an incomplete-rollback error until recovery is resolved.

## Monitoring and alerts

- Schedule `./shelfbox monitor` every 10 minutes from your own user account. It runs the same checks as `doctor`, stores failure state under `.shelbox/monitor-state.json`, and notifies only when the failure set changes or recovers.
- Add an executable `hooks/notify.sh` for mail, chat, or webhook delivery. The message is passed as its only argument; do not log secrets.
- Use an external uptime check for the loopback or public endpoint if you need to detect a whole-host outage; a local timer cannot report when the server is down.
- Use `./shelfbox diagnostics` for support bundles, never raw logs or `.env` files. Log excerpts require explicit opt-in and may contain user data.

## Updates

- Treat Shelfbox releases and Hermes image pins as separate update channels.
- Install Shelfbox releases only from verified archives with checksum verification and, where available, `gh attestation verify`. `./shelfbox release upgrade` refuses modified managed files and rolls back on failure while preserving `.env`, the Hermes pin, and user data.
- Check Hermes image updates with `./shelfbox update --check`; apply with `./shelfbox update --apply <digest-pinned-ref>` or `--latest`. A pre-update volume archive is written before switching and restored during rollback.
- Move the default Hermes pin only after compatibility, install, upgrade, migration, and rollback checks pass on both architectures. Existing deployments keep their pinned image until an explicit update.
- Do not run automatic code or image upgrades enabled by default. Schedule maintenance windows and take a fresh backup first.

## Release engineering

- Run the full CI workflow with `workflow_dispatch` before tagging a release; CI covers unit tests, syntax and shell checks, workflow lint, Gitleaks and Trivy scans, release archive verification, Hermes public-command compatibility, and Docker smoke tests on `amd64` and `arm64`.
- Build releases only from a clean commit tagged `vX.Y.Z` matching `VERSION` and a matching `CHANGELOG.md` section. Follow [release-checklist.md](release-checklist.md).
- Release artifacts include SHA-256 checksums, CycloneDX SBOM, release metadata with per-file hashes, and GitHub build provenance. Release upgrade verifies the archive checksum and rejects missing or extra managed-file hashes.
- Keep previous release archives available for rollback; supersede broken releases with a patch release instead of silently replacing published artifacts.

## Incident response

1. Stop changes and run `./shelfbox status --json`, `./shelfbox doctor --json`, and `./shelfbox logs --tail 100` from a trusted terminal.
2. Preserve `.shelbox/transactions/` and any archive named in a failed rollback message before restarting or restoring.
3. Restore from a verified local archive with `./shelfbox restore <archive>` while no other gateway mounts the volume.
4. After recovery, run `./shelfbox doctor`, verify authentication rejection and backup age, and keep a fresh backup.
