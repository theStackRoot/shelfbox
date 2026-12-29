# Backup and recovery

Shelfbox host backups are the authoritative disaster-recovery archive for Hermes state. Hermes also offers application-level `hermes backup` inside the container; it is WAL-safe while running but excludes regenerable data and is not a replacement for a full stopped-volume snapshot.

## Taking a backup

```bash
./shelfbox backup
./shelfbox backup --note "before upgrade" --keep 14
```

The backup command:

1. Refuses before stopping Hermes when less than 2 GiB of disk space is free.
2. Stops the Hermes service so SQLite state is consistent.
3. Archives the named `/opt/data` volume with a manifest and SHA-256 sidecar.
4. Restarts Hermes and verifies health.
5. Prunes old regular backups, keeping the newest 7 by default (`--keep 0` keeps all). Safety archives from restore and pre-update snapshots are retained separately, newest 3 per kind; failed recovery paths keep the archive named in the error.

Archives live in `backups/` with owner-only permissions. They contain Hermes credentials, provider keys, OIDC secrets or references, sessions, memories, skills, and workspace data, and they are **not encrypted**. Protect them accordingly.

A backup contains the Hermes data volume. It does not contain:

- Host `.env` configuration.
- `.shelbox/` generated remote profiles or provided TLS keys.
- Caddy account keys and certificates.
- Tailscale node identity and auth keys.
- Scheduler or host files outside the project directory.

Keep a secure copy of `.env` and any files required to recreate remote profiles. Reapply remote profiles on a new host.

## Restoring a backup

```bash
./shelfbox restore backups/shelfbox-backup-<timestamp>.tar.gz
```

Restore copies the archive and checksum into a private staging directory, validates the checksum, every manifest field and type, archive members and links, and extracts that same staged copy. No live volume contents change until all validation succeeds. It takes a pre-restore safety copy, stops Hermes, loads the archive into the volume, starts the effective stack, and verifies health and authentication. On failure it stops the new stack, restores the captured configuration and the pre-restore volume data, restarts the previous stack in its previous mode, and verifies it. If rollback is incomplete, it keeps the safety archive and the private `.shelbox/transactions/` recovery directory, prints their paths, and reports the failed checks. Never restore while another gateway is using the volume.

`.shelbox/` and remote containers are not restored automatically. Re-run the appropriate `./shelfbox remote ...` command after a new-host restore. The Webapp registration file inside the Hermes data volume is restored with the volume.

## New-host recovery

1. Install the same verified Shelfbox release archive on the new host and let `./install.sh` create the project directory, `.env`, and named data volume.
2. Copy the verified backup archive and checksum to the new host. Keep a secure copy of the old `.env` as a reference, but do not copy it wholesale into the new project directory yet.
3. Stop the fresh service with `./shelfbox stop`. Review the new `.env` using the old file as reference:
   - Set `HERMES_WEBAPP_PORT` and other host-specific values for the new host.
   - If the old deployment used a different Hermes image pin, set `HERMES_IMAGE` to that exact tag-and-digest pin and run `docker compose pull hermes` before restoring.
   - Set `SHELBOX_PROVIDER` to the provider recorded in the old `.env` so restore verifies the restored auth gate against the expected provider.
   - Keep `SHELBOX_REMOTE_MODE=local` with no remote `COMPOSE_FILE` until the restore and provider checks pass.
4. Run `./shelfbox restore <archive>` and let it start and verify the service.
5. Verify `./shelfbox status` and `./shelfbox doctor`.
6. Reapply provider and remote profile configuration as needed:
   - Model configuration and Hermes configuration are inside the restored volume.
   - Self-hosted OIDC: the provider config and secret are in the restored Hermes volume; verify the issuer and callback URL for the new public URL.
   - Nous Portal: the registration file is restored; register again only if the public URL changed.
   - Caddy: provide TLS material again, or use Let's Encrypt; account data was outside the Hermes backup.
   - Tailscale: authenticate the node again with a fresh auth key; node state was outside the Hermes backup.
   - Reapply the chosen remote profile only after the provider is verified, then rerun `./shelfbox doctor`.
7. Confirm only one Hermes gateway mounts the volume.

## Routine backup automation

Schedule backups from your own user account; Shelfbox installs no timer or root service. Example user cron entry on Linux or macOS:

```cron
17 4 * * * cd /home/you/shelfbox && ./shelfbox backup >> /home/you/.local/state/shelfbox-backup.log 2>&1
```

Example user-level systemd units (install under `~/.config/systemd/user/`, then `systemctl --user enable --now shelfbox-backup.timer`):

```ini
# shelfbox-backup.service
[Unit]
Description=Shelfbox stopped-volume backup
[Service]
Type=oneshot
WorkingDirectory=/home/you/shelfbox
ExecStart=/home/you/shelfbox/shelfbox backup
```

```ini
# shelfbox-backup.timer
[Unit]
Description=Run Shelfbox backup daily
[Timer]
OnCalendar=*-*-* 04:17:00
Persistent=true
[Install]
WantedBy=timers.target
```

Add `OnFailure=shelfbox-monitor.service` to the backup service to run the monitor immediately after a failed backup, and see [operations.md](operations.md#monitoring-and-alerts) for the monitor timer and optional `hooks/notify.sh` alert hook.

Scheduled runs inherit the mutation lock and fail cleanly with a non-zero exit status when another operation is active or backup verification fails. Do not overlap backups with manual updates or remote profile changes, and do not run a second gateway container against the `/opt/data` volume during backup or recovery. Hermes's WAL-safe `hermes backup` inside the container is a complementary app-level tool, not host disaster recovery; the stopped-volume archive remains authoritative. `./shelfbox status` shows latest backup age and `./shelfbox doctor` warns when no recent regular backup exists and fails on a stale backup.

## Encryption and offsite copies

Shelfbox does not bundle encryption keys or offsite storage. For offsite copies, encrypt archives externally before copying, for example with `age` or `gpg`, and keep keys outside the host and outside the backup archive:

```bash
age -r "$AGE_RECIPIENT" -o shelfbox-backup.tar.gz.age shelfbox-backup.tar.gz
```

Test restores periodically. A backup that has never been restored is not a recovery plan.
