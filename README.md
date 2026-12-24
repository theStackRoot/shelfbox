# Shelfbox

> Hermes Float Box (`hermes-float-box`) — one-command Hermes Agent deployment on Linux with Docker.

**Status:** Phase 1. Deploys the official Hermes Agent image with a loopback-only authenticated Webapp, safe backup/restore, digest-pinned updates with rollback, and hardening/doctor checks.

## What Shelfbox does

- Uses the official `nousresearch/hermes-agent` image, pinned to `v1.0.8` by multi-arch digest.
- Runs the gateway and Webapp at `http://127.0.0.1:9120` (configurable loopback port).
- Publishes only the Webapp port on loopback. The API server is not enabled or published.
- Stores all Hermes state in a named Docker volume at `/opt/data` and restricts `/opt/data/logs` to `hermes` (`0700`).
- Creates a Webapp username and scrypt password hash, plus a persistent session-signing secret.
- Re-running `install.sh` preserves existing data and credentials.
- Leaves model provider and model selection to the Webapp onboarding flow.
- Hardens the container by default: drops all capabilities except the minimal s6 set, disables privilege escalation, confines agent writes to `/opt/data`, disables YOLO mode, and caps memory/CPU/PIDs/open files and logs.
- Adds `./shelfbox` for status, doctor checks, stopped-volume backups with checksum/manifest and retention, validated restore with safety copy and rollback, and digest-pinned updates (including latest-stable resolution) with automatic rollback.

## Requirements

- Linux on `amd64` or `arm64`
- Docker Engine with the Docker Compose v2+ plugin (`docker compose`)
- `curl`
- `python3` (for the `./shelfbox` day-2 CLI and tests)
- A user allowed to run `docker` (member of the `docker` group, or equivalent access)
- At least 1 GB RAM and 1 CPU; 2–4 GB RAM and 2 CPUs recommended
- Outbound network access to pull the Hermes image on first install

No host package installation or systemd unit creation is performed by `install.sh`.

## Install

From this directory:

```bash
./install.sh
```

The installer checks the platform, Docker access, required files, and loopback port before
creating containers or volumes. On first install it:

1. Creates `.env` from `.env.example` with mode `0600` (an existing `.env` is preserved).
2. Pulls the pinned Hermes image.
3. Prompts for a Webapp username and a hidden password (minimum 12 characters).
4. Stores only the password hash and a signing secret in the Hermes data volume.
5. Starts Hermes, waits for `/api/health` on the container health check, and verifies the
   auth gate and unauthenticated rejection on the host port.
6. Prints the Webapp URL and lifecycle commands.

Open `http://127.0.0.1:9120`, sign in, then configure your model provider and model in the
Webapp. Provider keys are not requested or stored by the installer.

### Non-interactive credentials

For automation only, supply first-run credentials without putting the password in argv:

```bash
printf '%s\n' "$PASSWORD" | ./install.sh --webapp-username admin --webapp-password-stdin
```

The flags apply only when credentials are not yet configured. If valid credentials already
exist in the data volume, the installer preserves them and skips prompts. Password input is
not placed in `.env`, container environment variables, command arguments, or logs.

### Configuration

`.env` controls deployment settings:

| Variable | Default | Purpose |
|---|---|---|
| `HERMES_IMAGE` | Pinned `v1.0.8` digest in `.env.example` | Official Hermes image. Override only when testing another tag or image. |
| `HERMES_WEBAPP_PORT` | `9120` | Loopback host port for the Webapp. The container always listens on `9120`. |

The minimal supported values are in `.env.example`. The Webapp stays bound to `127.0.0.1`.
Do not change the published address to `0.0.0.0` for public access; use a TLS reverse proxy or
tunnel with OAuth/LAN sign-in outside v0.

## Lifecycle

Use `./shelfbox` from the project directory:

| Command | Purpose |
|---|---|
| `./shelfbox status` | image pin, container state/health, URL, volume, latest backup |
| `./shelfbox doctor [--quiet]` | check hardening, container health/restarts, loopback-only port, logs `0700`, Webapp auth gate, backups, disk |
| `./shelfbox logs [-f] [--tail N]` | show container logs |
| `./shelfbox start` / `stop` / `restart` | control the service and verify health |
| `./shelfbox backup [--note TEXT] [--keep N]` | stop, archive `/opt/data` with manifest + SHA-256 sidecar, prune old regular backups, restart and verify |
| `./shelfbox restore <archive>` | validate archive, keep pre-restore safety copy, restore data, verify health, roll back on failure |
| `./shelfbox update --check [--ref REF]` | read-only: compare current pin with explicit ref or newest stable official release |
| `./shelfbox update --latest` | resolve newest stable official tag to multi-arch digest, pin it, back up, apply, verify, roll back on failure |
| `./shelfbox update --apply <ref>` | apply an explicit digest-pinned official image |
| `./shelfbox uninstall [--purge] [--yes]` | remove container/network; keep data volume/backups unless purged with typed confirmation |

Direct Compose commands still work:

```bash
docker compose logs -f hermes   # follow logs
docker compose stop hermes      # stop the service
docker compose start hermes     # start it again
docker compose down             # remove container and network; keep data volume
docker compose down -v          # destructive: delete container and Hermes data volume
```

`docker compose down -v` deletes all Hermes state, including Webapp credentials, provider
keys, sessions, and workspace data; use `./shelfbox backup` first. `./shelfbox backup` stops
the service for consistency because Hermes state includes a SQLite database. Backups live
under `./backups/` (`0700`; archives and sidecars `0600`) and contain secrets — treat them as
sensitive. Keep the newest 7 regular backups by default (`--keep N`; `--keep 0` keeps all);
pre-update and pre-restore safety archives are retained.

Updates never follow a floating tag at runtime. `./shelfbox update --check` without `--ref`
resolves the newest stable official `vX.Y.Z` release to a digest; `--latest` pins that exact
digest before pulling, stops, takes a pre-update backup, rewrites `.env` (`HERMES_IMAGE`),
recreates, verifies, and restores the old `.env` + image + data on failure. Existing
installations are never moved to a new default pin unless you run the update. New installs
keep using the digest pinned in `.env.example`/`compose.yaml`; bump those only after
verifying a release.

## Scope and limitations

Phase 1 targets one local Linux host and one Shelfbox instance per directory:

- No Docker auto-install, remote access, TLS, reverse proxy, or OAuth access.
- No custom image, desktop app, systemd timers, automatic scheduled updates, or messaging bots.
- No browser-based installer; the terminal installer is the entry point.
- Each copied project directory is a separate Compose project and data volume. Use a
  distinct `.env` port for each instance.
- The official image's first-run setup remains available through the Webapp. Advanced
  provider-related secrets belong in the Webapp or Hermes configuration, not `.env`.
- Rollback restores the pre-update archive, so data written after a successful upgrade is
  lost if you roll back manually later; take a fresh backup first.

## Tests

Unit tests (no Docker needed) cover CLI helpers: image ref parsing, latest-stable tag
selection, env atomic writes, compose hardening checks, archive checksum/manifest/path
guards, backup pruning, update apply/rollback and restore rollback:

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

`tests/smoke.sh` copies deployment files to a temporary run directory, tests fresh install,
auth enforcement and sign-in, secret non-leakage, restart and Compose recreation persistence,
installer reruns, preflight failures, and Phase 1 CLI status/doctor/backup/restore/tamper/update-check.
It needs Docker access plus `curl` and `python3`.

```bash
SHELFBOX_TEST_ROOT=/home/ubuntu/docker tests/smoke.sh
```

The test root defaults to `${TMPDIR:-/tmp}/shelfbox-tests`. Containers, networks, and volumes
created by the test are removed afterward. Logs are retained under `$SHELFBOX_TEST_ROOT/logs/`.

## References

- [Hermes Agent Docker setup](https://hermesagent.com/docs/user-guide/docker)
- [Hermes Agent releases](https://github.com/NousResearch/hermes-agent/releases)
- [Webapp authentication](https://hermesagent.com/docs/user-guide/features/webapp-auth)
