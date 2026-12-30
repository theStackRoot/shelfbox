# Daily operations

Run Shelfbox commands from the project directory that contains `shelfbox`, `.env`, and the Compose files.

## Status and diagnostics

```bash
./shelfbox --version
./shelfbox status
./shelfbox status --json
./shelfbox doctor
./shelfbox doctor --quiet
./shelfbox doctor --json
./shelfbox monitor
./shelfbox diagnostics
./shelfbox diagnostics --logs
./shelfbox logs --tail 100
./shelfbox logs -f
```

`status` reports the Shelfbox release version, deployment state schema, Hermes image pin, container state and health, Webapp listener/auth-gate state, auth provider, remote mode, public URL, trusted proxies, volume, backups, and latest backup age. `status --json` emits deterministic, redacted JSON using schema version `1`; `status` exits `0` for a readable status, including a stopped deployment. `doctor` is local and read-only. It checks the Shelfbox version, Python, Docker Engine and Compose versions, `.env` permissions, image pin, resolved-Compose hardening, disk space, remote access checks, bounded trusted proxies, Webapp configuration/auth compatibility, container health and restarts, published ports, backups/backup age, and Webapp auth state. `doctor` exits `0` when there are no failed required checks and `1` when any required check fails; `--json` emits the same schema-versioned, redacted payload with stable check ordering. Both JSON commands perform no upload and no telemetry.

`diagnostics` writes an owner-only local archive with `manifest.json` containing version/host/Docker facts, status and doctor JSON/text, sanitized resolved Compose configuration, redacted `hermes webapp --status`, `hermes status --full`, and `hermes doctor` output, selected container state, and safe recovery notes. It excludes `.env`, Hermes secret files, data-volume contents, backups, Tailscale auth keys, TLS private keys, and registration files/secrets. Container/Hermes log excerpts are omitted unless `--logs` is explicitly passed; logs may contain user data, so a warning is printed and the manifest records `logs_included`. Never upload the archive automatically.

### JSON schema v1

`status --json` and `doctor --json` emit sorted, redacted JSON with `schema: 1` (and `schema_version: 1`) and `product: "shelfbox"`. Common fields include `version`, `image_pin`, `provider`/`effective_provider`, `remote_mode`, `webapp` (`listener`, `auth_gate`, `anonymous_rejected`, providers), `webapp_listener`, `auth_gate`, `backups` (`count`, `latest`, `age_hours`, `stale`), and `backup_age_hours`. `doctor --json` adds `ok`, stable ordered `checks` (`name`, `status`, `ok`, `warning`, `detail`), and `summary` counts. Exit codes: `status --json` returns `0` for readable status (including a stopped deployment); `doctor --json` returns `0` when no required check fails (warnings allowed) and `1` when a required check fails. Invalid deployment state or command errors return `1` with a redacted error message.

Logs can contain user data, prompts, tool output, or credentials accidentally printed by applications. Do not share raw logs publicly. Use `./shelfbox logs` only from a trusted terminal. Shelfbox redacts active passwords, OIDC secrets, Tailscale auth keys, tokens, private-key blocks, password hashes, and secret-shaped key/value lines from command errors and diagnostics.

### Monitoring and alerts

`./shelfbox monitor` runs the same checks as `doctor` and compares failed required checks with the previous run stored in `.shelbox/monitor-state.json`. It prints and notifies only when the failure set changes: once when a problem appears (or changes), and once when the deployment recovers. The command exits `0` after recording state so a timer does not repeatedly fail while an operator investigates; use `./shelfbox doctor --quiet` when a failure exit code is required.

To deliver alerts outside the local journal, create an executable user-owned hook at `hooks/notify.sh`. It receives the complete message as its only argument and must not print secrets. Shelfbox runs it with a 60-second timeout and never fails the monitor command if the hook fails:

```bash
mkdir -p hooks
cat > hooks/notify.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
# Deliver "$1" with your own mail, webhook, or chat tool.
printf '%s\n' "$1" >> "$HOME/.local/state/shelfbox-alerts.log"
EOF
chmod 700 hooks/notify.sh
```

Schedule monitoring and backups from your own user account; Shelfbox installs no daemon or root service. Example user-level timers under `~/.config/systemd/user/` (adjust the working directory to your project path):

```ini
# shelfbox-monitor.service
[Unit]
Description=Shelfbox health monitor
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=/home/you/shelfbox
ExecStart=/home/you/shelfbox/shelfbox monitor
```

```ini
# shelfbox-monitor.timer
[Unit]
Description=Run Shelfbox monitoring every 10 minutes

[Timer]
OnBootSec=5min
OnUnitActiveSec=10min
Persistent=true

[Install]
WantedBy=timers.target
```

Enable with `systemctl --user daemon-reload && systemctl --user enable --now shelfbox-monitor.timer shelfbox-backup.timer`. On a headless Linux server, run `loginctl enable-linger "$USER"` if your distribution requires it for user timers to run while you are logged out. On macOS, schedule the same commands with a `launchd` agent or cron instead of systemd.

## Lifecycle

```bash
./shelfbox start
./shelfbox stop
./shelfbox restart
```

`start`, `stop`, and `restart` cover every service in the active profile: `hermes` only in local mode, or `hermes` plus `caddy` or `tailscale` in remote mode. Stop waits until every active service has stopped; restart restarts the full active stack and verifies Hermes health plus edge service status.

Each mutating command (`install`, `start`, `stop`, `restart`, `provider`, `remote`, `backup`, `restore`, `update --apply/--latest`, and `uninstall`) takes one owner-only OS lock per project at `.shelfbox.lock`. The lock is non-blocking and releases automatically if a process crashes. A concurrent mutation fails cleanly and names the running operation; read-only commands remain available. Do not delete `.shelfbox.lock` while an operation is active.

Configuration changes (install reconciliation, providers, remote profiles, updates, and restores) are transactional. Shelfbox stops the affected service after validation, captures host `.env`, generated `.shelbox/` files, Hermes configuration and secret files, registration state, and service/profile state, then applies, starts the effective stack, and verifies health and authentication before clearing the snapshot. On failure it restores the snapshot, restarts the previous stack in its previous mode, verifies it, and reports each rollback check. An incomplete rollback keeps private recovery files under `.shelbox/transactions/` and prints their paths; never claim restoration from an incomplete rollback.

Each command verifies service health after changing state. Use `./shelfbox status` or `./shelfbox doctor` if verification fails.

Direct Compose commands also use the active profile from `COMPOSE_FILE` in `.env`:

```bash
docker compose logs -f hermes
docker compose stop hermes
docker compose start hermes
docker compose down
```

Do not run another Hermes gateway container against the same `/opt/data` volume.

## Providers

```bash
./shelfbox provider show
./shelfbox provider set basic
./shelfbox provider set self-hosted \
  --issuer https://idp.example.com/realms/hermes \
  --client-id hermes-web
./shelfbox provider set nous --public-url https://hermes.example.com
```

- `basic` is the default local username/password provider and is allowed only while remote mode is local.
- `self-hosted` configures OIDC issuer, client ID, scopes, optional clock-skew leeway, and an optional client secret read from standard input.
- `nous` runs the official `hermes webapp register --public-url ...` flow and requires an authenticated Nous Portal session in the Hermes volume.

Secrets are never printed by `provider show` or `status`.

## Remote profiles

```bash
./shelfbox remote show
./shelfbox remote caddy --domain hermes.example.com --email admin@example.com
./shelfbox remote tailscale --hostname hermes \
  --public-url https://hermes.<tailnet>.ts.net --auth-key-stdin
./shelfbox remote local
```

Remote access requires a real provider. See [remote-access.md](remote-access.md).

## Backups

```bash
./shelfbox backup
./shelfbox backup --note "before model change" --keep 14
./shelfbox restore backups/shelfbox-backup-<timestamp>.tar.gz
```

Backups stop the service briefly, archive the named Hermes data volume with a manifest and SHA-256 sidecar, restart, and verify health. Regular backups keep the newest 7 by default. Archives are owner-only and contain secrets. See [backup-and-recovery.md](backup-and-recovery.md).

## Updates

```bash
./shelfbox update --check
./shelfbox update --check --ref <digest-pinned-ref>
./shelfbox update --apply <digest-pinned-ref>
./shelfbox update --latest
```

`./shelfbox update` manages the Hermes image only. A new Shelfbox release is installed separately from a verified local release archive:

```bash
./shelfbox release upgrade <verified-release-archive.tar.gz>
```

See [upgrades.md](upgrades.md).

## Uninstall

Keep data and backups:

```bash
./shelfbox uninstall
```

Remove runtime, generated remote files, data volume, and backups with typed confirmation:

```bash
./shelfbox uninstall --purge --yes
```

Take a backup before purging. Caddy and Tailscale remote state is not included in Hermes data backups; reapply or clean it separately. `docker compose down -v` is destructive and deletes the Hermes data volume.
