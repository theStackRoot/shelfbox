# Backup and recovery

Shelfbox host backups are the authoritative disaster-recovery archive for Hermes state. Hermes also offers application-level `hermes backup` inside the container; it is WAL-safe while running but excludes regenerable data and is not a replacement for a full stopped-volume snapshot.

## Taking a backup

```bash
./shelfbox backup
./shelfbox backup --note "before upgrade" --keep 14
```

The backup command:

1. Stops the Hermes service so SQLite state is consistent.
2. Archives the named `/opt/data` volume with a manifest and SHA-256 sidecar.
3. Restarts Hermes and verifies health.
4. Prunes old regular backups, keeping the newest 7 by default (`--keep 0` keeps all). Safety archives from restore and pre-update snapshots are retained separately.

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

Restore validates the checksum and archive structure, takes a pre-restore safety copy, stops Hermes, loads the archive into the volume, restarts, and verifies health. On failure it attempts to put the previous data back. Never restore while another gateway is using the volume.

`.shelbox/` and remote containers are not restored automatically. Re-run the appropriate `./shelfbox remote ...` command after a new-host restore. The Webapp registration file inside the Hermes data volume is restored with the volume.

## New-host recovery

1. Install the same verified Shelfbox release archive on the new host and let `./install.sh` create the project directory, `.env`, and named data volume.
2. Copy the verified backup archive and checksum to the new host. Keep a secure copy of the old `.env` as a reference, but do not copy it wholesale into the new project directory yet.
3. Stop the fresh service with `./shelfbox stop`. Review the new `.env` using the old file as reference:
   - Set `HERMES_WEBAPP_PORT` and other host-specific values for the new host.
   - If the old deployment used a different Hermes image pin, set `HERMES_IMAGE` to that exact tag-and-digest pin and run `docker compose pull hermes` before restoring.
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

Schedule backups from your own user account; Shelfbox installs no timer or root service. Example user cron entry:

```cron
17 4 * * * cd /home/you/shelfbox && ./shelfbox backup >> /home/you/.local/state/shelfbox-backup.log 2>&1
```

Do not overlap backups with manual updates or remote profile changes. A user-level systemd timer or another scheduler works equally well as long as it runs as the deployment owner and preserves exit status.

## Encryption and offsite copies

Shelfbox does not bundle encryption keys or offsite storage. For offsite copies, encrypt archives externally before copying, for example with `age` or `gpg`, and keep keys outside the host and outside the backup archive:

```bash
age -r "$AGE_RECIPIENT" -o shelfbox-backup.tar.gz.age shelfbox-backup.tar.gz
```

Test restores periodically. A backup that has never been restored is not a recovery plan.
