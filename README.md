# Shelfbox

Shelfbox is a production-oriented Linux server product for running the official Hermes Agent Docker image as a single-owner, single-host deployment, with local macOS Docker Desktop support. It provides a terminal CLI, the official Hermes Webapp, verified releases, and host-side backup, update, and recovery workflows.

Shelfbox is not a desktop app, a permanent management console, or a multi-user platform. Hermes owns onboarding, model setup, profiles, agents, messaging, and application backups. The official Webapp is on port `9120`; the deprecated `9119` dashboard is unsupported.

## What Shelfbox provides

- Official `nousresearch/hermes-agent` image pinned by tag and multi-arch digest; no custom image.
- Official Hermes Webapp on container port `9120`, published only on host loopback by default.
- Named Docker volume at `/opt/data` for WAL-safe SQLite state; immutable `/opt/hermes`; official entrypoint and supervision preserved.
- Local-only basic auth bootstrap, self-hosted OIDC, and Nous Portal OAuth provider selection.
- Opt-in Caddy HTTPS and Tailscale Serve profiles with a bounded edge network and no public Hermes ports.
- Stopped-volume backups with manifests and SHA-256 checksums; validated restore with safety copy.
- Host-side digest-pinned Hermes image updates with pre-update backup, disk-space preflight, and rollback.
- `status`, `doctor`, `monitor`, `logs`, lifecycle, provider, remote, backup, restore, update, and uninstall commands.
- Versioned release archives with checksums, changelog, release notes, SBOM, and build provenance.

## Requirements

- Linux on `amd64` or `arm64`; tested on Ubuntu 24.04 LTS in CI. Local loopback operation is also supported on macOS with Docker Desktop.
- Docker Engine `24.0.0` or newer with the Compose plugin `2.21.0` or newer.
- Python `3.10` or newer and `curl`; normal-user access to Docker.
- At least 2 GiB free disk and 1 GB RAM; 5 GiB free disk, 2–4 GB RAM, and 2 CPUs recommended.
- Outbound HTTPS access to pull container images.
- For remote profiles: a real authentication provider; Caddy uses ports 80/443 by default; Tailscale Serve needs `/dev/net/tun`.

See [docs/support-matrix.md](docs/support-matrix.md) for the exact support contract. Unsupported host configurations fail preflight.

## Install

### One-command install

On Linux or macOS with Docker already installed and running (Docker Desktop on macOS):

```bash
curl -fsSL https://raw.githubusercontent.com/theStackRoot/shelfbox/main/get.sh | bash
```

The bootstrapper downloads the latest stable release, verifies its SHA-256 checksum and archive contents, extracts it into `$HOME/shelfbox`, and runs `./install.sh`. It passes install flags after `bash -s --`, supports `SHELBOX_VERSION` and `SHELBOX_INSTALL_DIR`, and uses `release upgrade` when pointed at an existing installation. It does not install Docker or Python. See [docs/installation.md](docs/installation.md#one-command-install).

### Install from a verified release

Download the release archive, checksums, SBOM, and release notes from GitHub Releases. Verify the archive before extracting it:

```bash
# Replace <version> with the release version, for example 0.1.0.
sha256sum -c "shelfbox-v<version>.tar.gz.sha256"
tar -xzf "shelfbox-v<version>.tar.gz"
cd "shelfbox-v<version>"
./install.sh
```

Then open `http://127.0.0.1:9120`, sign in, and complete model and agent setup in the Hermes Webapp. Use `./install.sh --browser` if you prefer a one-time loopback browser page for the initial Webapp credentials. See [docs/installation.md](docs/installation.md) and [docs/first-run.md](docs/first-run.md).

Source checkouts are for development and contribution. The supported production install path starts from a verified release archive.

## Verify a release

Release assets include `SHA256SUMS`, a CycloneDX SBOM, release notes, and GitHub build provenance when built by the release workflow.

```bash
sha256sum -c SHA256SUMS
gh attestation verify "shelfbox-v<version>.tar.gz" --repo theStackRoot/shelfbox
```

`./shelfbox --version` reports the Shelfbox release. The Hermes image pin is separate and appears in `./shelfbox status`.

## Daily operations

Run commands from the Shelfbox directory:

| Command | Purpose |
| --- | --- |
| `./shelfbox status [--json]` | Show Shelfbox version, Hermes image pin, container, Webapp listener/auth gate, provider, remote mode, volume, and latest backup age. |
| `./shelfbox doctor [--quiet] [--json]` | Check support-matrix versions, resolved-Compose hardening, exposure, auth, remote files, backups, and disk. |
| `./shelfbox monitor` | Run doctor checks for scheduled monitoring and notify only when health state changes. |
| `./shelfbox diagnostics [--logs]` | Write a local owner-only redacted support archive; logs require explicit opt-in. |
| `./shelfbox logs [-f] [--tail N]` | Read Hermes container logs. |
| `./shelfbox start` / `stop` / `restart` | Control the service and verify health. |
| `./shelfbox provider show` | Show the configured auth provider without secrets. |
| `./shelfbox provider set ...` | Configure `basic`, `self-hosted`, or `nous`. |
| `./shelfbox remote show` / `caddy` / `tailscale` / `local` | Manage opt-in remote access profiles. |
| `./shelfbox backup` | Stop, archive `/opt/data`, verify, restart, and prune old regular backups. |
| `./shelfbox restore <archive>` | Validate and restore a backup with safety copy and rollback on failure. |
| `./shelfbox update --check` / `--latest` / `--apply <ref>` | Check, apply, or resolve a digest-pinned Hermes image update. |
| `./shelfbox release upgrade <archive>` | Upgrade Shelfbox from a verified release archive without changing the Hermes image pin or user data. |
| `./shelfbox uninstall [--purge] [--yes]` | Remove runtime; keep data and backups unless purged. |

`./shelfbox update` updates the Hermes image, never the Shelfbox release. `./shelfbox release upgrade` upgrades Shelfbox separately. See [docs/upgrades.md](docs/upgrades.md).

## Security model

- Hermes is single-owner. Anyone who can sign in to the Webapp controls the agent and its tools.
- Basic auth is for local loopback use only. Remote access requires self-hosted OIDC or Nous Portal OAuth.
- For self-hosted OIDC, restrict the identity-provider application to the owner account. Hermes may otherwise admit additional accounts as owners.
- Docker access is equivalent to root on the host. Treat membership in the `docker` group as privileged access.
- Backups contain Hermes secrets and user data. They are unencrypted by default; store and copy them accordingly.
- Tailscale Serve exposes the node hostname in Certificate Transparency logs. Never enable Funnel or publish Hermes ports directly.
- Shelfbox stores no cloud keys, has no telemetry, and does not upload diagnostics.

Read [docs/product-contract.md](docs/product-contract.md), [docs/remote-access.md](docs/remote-access.md), and [SECURITY.md](SECURITY.md) before exposing an instance beyond loopback.

## Documentation

- [Product contract](docs/product-contract.md) — scope, ownership, versions, compatibility, and non-goals.
- [Support matrix](docs/support-matrix.md) — supported hosts, versions, and tested configurations.
- [Production readiness](docs/production-readiness.md) — operational controls for hosts, network, backups, monitoring, updates, releases, and incidents.
- [Installation](docs/installation.md) — verified archive install, configuration, and non-interactive setup.
- [First run](docs/first-run.md) — Webapp access and provider onboarding.
- [Daily operations](docs/operations.md) — CLI commands, Compose access, and lifecycle.
- [Backup and recovery](docs/backup-and-recovery.md) — backups, restore, and new-host recovery.
- [Upgrades](docs/upgrades.md) — separate Shelfbox release and Hermes image upgrades.
- [Remote access](docs/remote-access.md) — OIDC, Nous, Caddy HTTPS, and Tailscale Serve.
- [Troubleshooting](docs/troubleshooting.md) — common failures and safe diagnosis.
- [Release checklist](docs/release-checklist.md) — release build and publication gates.
- [Changelog](CHANGELOG.md) — released changes and hotfix policy.
- [Security policy](SECURITY.md) — reporting and supported versions.

## Development

Unit tests run without Docker; tests that resolve Compose files locally skip when the Docker CLI is unavailable:

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

Docker smoke tests cover fresh install, lifecycle, auth enforcement, backups, restore, update checks, failed-update safety, provider switching, and optional Caddy remote access. The separate upgrade smoke starts a pinned `v1.0.8` data volume and upgrades it to `v1.1.2`:

```bash
SHELFBOX_SMOKE_REMOTE=1 tests/smoke.sh
tests/upgrade-smoke.sh
```

Compatibility checks exercise the public Hermes commands Shelfbox depends on:

```bash
tests/compatibility.sh \
  "nousresearch/hermes-agent:v1.0.8@sha256:9e2becbb852d515be0261ae813bffbfc5bd0389446e90e7518f93b4d58be90a0" \
  "nousresearch/hermes-agent:v1.1.2@sha256:9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312"
```

Release builds require a clean tagged checkout and run the unit suite, secret scan, deterministic archive build, SBOM generation, and checksum verification:

```bash
scripts/build-release.py --output dist
scripts/verify-release-build.sh
```

## References

- [Hermes Agent Docker setup](https://hermesagent.com/docs/user-guide/docker)
- [Hermes Agent releases](https://github.com/NousResearch/hermes-agent/releases)
- [Hermes Webapp authentication](https://hermesagent.com/docs/user-guide/features/webapp-auth)
