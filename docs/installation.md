# Installation

Install Shelfbox on a supported Linux host from a verified release archive. Source checkouts are for development; production hosts should install tagged release artifacts.

## 1. Verify the release

Download `shelfbox-v<version>.tar.gz` and its checksum from GitHub Releases. In the download directory:

```bash
sha256sum -c "shelfbox-v<version>.tar.gz.sha256"
```

The archive contains `shelfbox`, `install.sh`, Compose files, `.env.example`, `VERSION`, `RELEASE.json`, `sbom.cdx.json`, license, README, security policy, changelog, and documentation. The release assets also include `SHA256SUMS`, release notes, SBOM, and GitHub build provenance.

```bash
gh attestation verify "shelfbox-v<version>.tar.gz" --repo theStackRoot/shelfbox
```

## 2. Extract and run preflight

```bash
tar -xzf "shelfbox-v<version>.tar.gz"
cd "shelfbox-v<version>"
./install.sh --version
./install.sh
```

`install.sh` is a thin host-preflight entry point. It checks the host prerequisites, then delegates installation and reconciliation to `./shelfbox install`. Before creating `.env`, containers, networks, or volumes, the installer checks:

- Linux and `amd64`/`arm64`.
- Docker CLI, daemon access, Docker Engine version, and Compose plugin version.
- Python version, `curl`, required Compose files, `VERSION`, and `.env.example`.
- Any Compose overrides referenced by `COMPOSE_FILE` in an existing `.env`.
- Deployment state version compatibility.
- The selected loopback host port and the resolved Compose configuration.

Failure stops installation without creating a new deployment. Mutating operations use one owner-only OS lock per project (`.shelfbox.lock`); a busy instance reports the running operation instead of overlapping changes. Read-only commands such as `status`, `doctor`, and `logs` remain available.

## 3. First install behaviour

On a first install the installer:

1. Pulls and probes the public Hermes command contract on the target image.
2. Prompts for a Webapp username and a hidden password of at least 12 characters, or uses the optional one-time loopback browser handoff when `--browser` is requested.
3. Copies `.env.example` to `.env` with mode `0600`.
4. Reconciles only Shelfbox-managed Webapp fields and sets credentials through the public `hermes webapp password --username ... --password-stdin` command.
5. Starts the effective stack and waits for health.
6. Verifies the active profile, provider, auth gate, anonymous rejection, and sign-in.
7. Prints the loopback URL and lifecycle commands.

The Webapp is at `http://127.0.0.1:9120` by default. No model provider key is requested by the installer; configure the model and agent in the Hermes Webapp after signing in.

All configuration changes are transactional. The installer captures host `.env`, generated profile files, Hermes configuration and secrets, registration state, and service state before applying changes. It removes the rollback snapshot only after startup and verification succeed. If a change fails, it restores the captured state, restarts the previous stack in its previous mode, and verifies it. If rollback is incomplete, Shelfbox keeps the private recovery files under `.shelbox/transactions/`, prints their paths, and lists the failed checks instead of claiming restoration.

Re-running `./install.sh` preserves existing data, credentials, provider selection, active remote profile, and unrelated Hermes configuration. It reconciles only Shelfbox-managed fields and repairs partial Webapp configuration.

## Non-interactive credentials

For automation, pass first-run credentials without exposing the password in argv:

```bash
printf '%s\n' "$PASSWORD" | ./install.sh \
  --webapp-username admin \
  --webapp-password-stdin
```

The password must be 12–1024 characters, at most 1024 bytes, and contain no control characters. The flags apply only when valid credentials do not already exist. Passwords are not written to `.env`, Compose output, logs, or command arguments.

## Optional browser-assisted first run

Terminal setup is the default and fallback. On a first run that still needs credentials, request the bounded browser handoff instead:

```bash
./install.sh --browser
```

The installer binds an ephemeral HTTP server on `127.0.0.1` only, prints a one-time token URL, and collects only the initial Webapp username and password. The page checks the one-time token, browser Origin, and CSRF token, sends no permissive CORS headers, never accepts remote connections, and shuts down on completion, cancellation, failure, or timeout. After saving credentials through the same locked install operation and public `hermes webapp password` path, it redirects to the official Hermes Webapp for model, provider, and profile onboarding. The handoff is not a management console and exposes no backup, restore, update, remote-profile, logs, or secret actions.

## Configuration

`.env` controls host deployment settings:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SHELBOX_STATE_VERSION` | `1` | Deployment state format version. |
| `HERMES_IMAGE` | Pinned `v1.1.2` digest in `.env.example` | Official digest-pinned Hermes image. Change through `./shelfbox update`. |
| `HERMES_WEBAPP_PORT` | `9120` | Loopback host port for the Webapp. Container port stays `9120`. |
| `SHELBOX_PROVIDER` | `basic` | Auth provider: `basic` (local only), `self-hosted`, or `nous`. |
| `SHELBOX_REMOTE_MODE` | `local` | Managed by `./shelfbox remote`: `local`, `caddy`, or `tailscale`. |
| `COMPOSE_FILE` | unset | Written by remote modes as `compose.yaml:compose.<mode>.yaml`. |

Remote settings such as public URL, edge subnet, TLS mode, and host UID/GID are written by `./shelfbox remote`. `.env` must remain mode `0600` and must never be committed. Unknown keys and comments in `.env` are preserved.

## What installation does not do

- No root installer, host package installation, systemd unit, or global `/opt/shelfbox` directory.
- No custom Hermes image or host bind mount for `/opt/data`.
- No public listener by default.
- No automatic firewall or DNS changes.
- No permanent Shelfbox web console.
