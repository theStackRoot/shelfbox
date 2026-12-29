# Daily operations

Run Shelfbox commands from the project directory that contains `shelfbox`, `.env`, and the Compose files.

## Status and diagnostics

```bash
./shelfbox --version
./shelfbox status
./shelfbox doctor
./shelfbox doctor --quiet
./shelfbox logs --tail 100
./shelfbox logs -f
```

`status` reports the Shelfbox release version, deployment state schema, Hermes image pin, container state and health, Webapp URL, auth provider, remote mode, public URL, trusted proxies, volume, and backup count.

`doctor` is local and read-only. It checks the Shelfbox version, Python, Docker Engine and Compose versions, `.env` permissions, image pin, container hardening, disk space, remote access checks, container health and restarts, published ports, backups, and Webapp auth state. It exits non-zero when a required check fails.

Logs can contain user data, prompts, tool output, or credentials accidentally printed by applications. Do not share raw logs publicly. Use `./shelfbox logs` only from a trusted terminal.

## Lifecycle

```bash
./shelfbox start
./shelfbox stop
./shelfbox restart
```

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

`./shelfbox update` manages the Hermes image only. A new Shelfbox release is installed separately. See [upgrades.md](upgrades.md).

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
