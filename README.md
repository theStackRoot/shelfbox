# Shelfbox

> Hermes Float Box (`hermes-float-box`) — one-command Hermes Agent deployment on Linux with Docker.

**Status:** Phase 2. The default install remains local loopback with SSH-tunnel access. Optional remote access adds real identity providers (self-hosted OIDC or Nous Portal OAuth), an opt-in Caddy HTTPS reverse proxy, and an opt-in Tailscale Serve tailnet profile.

## What Shelfbox does

- Uses the official `nousresearch/hermes-agent` image, pinned to `v1.0.8` by multi-arch digest.
- Runs the gateway and Webapp at `http://127.0.0.1:9120` (configurable loopback port).
- Publishes only the loopback Webapp port by default. The API server is not enabled or published.
- Stores all Hermes state in a named Docker volume at `/opt/data` and restricts `/opt/data/logs` to `hermes` (`0700`).
- Creates a Webapp username and scrypt password hash, plus a persistent session-signing secret.
- Re-running `install.sh` preserves existing data, credentials, and provider selection.
- Leaves model provider and model selection to the Webapp onboarding flow.
- Hardens the container by default: drops all capabilities except the minimal s6 set, disables privilege escalation, confines agent writes to `/opt/data`, disables YOLO mode, and caps memory/CPU/PIDs/open files and logs.
- Adds `./shelfbox` for status, doctor checks, stopped-volume backups with checksum/manifest and retention, validated restore with safety copy and rollback, digest-pinned updates with automatic rollback, provider selection, and opt-in remote profiles.

## Requirements

- Linux on `amd64` or `arm64`
- Docker Engine with the Docker Compose v2+ plugin (`docker compose`)
- `curl`
- `python3` (for the `./shelfbox` day-2 CLI and tests)
- A user allowed to run `docker` (member of the `docker` group, or equivalent access)
- At least 1 GB RAM and 1 CPU; 2–4 GB RAM and 2 CPUs recommended
- Outbound network access to pull images on first use
- For remote profiles: a configured real auth provider (`self-hosted` or `nous`); Caddy uses host ports 80/443; Tailscale TUN mode needs `/dev/net/tun`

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

### Local access with SSH tunnel

The default install binds only to `127.0.0.1`. For remote access without opening firewall
ports, keep the default `basic` provider and use an SSH tunnel:

```bash
ssh -L 9120:127.0.0.1:9120 user@your-host
# then open http://127.0.0.1:9120 locally
```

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
| `SHELBOX_PROVIDER` | `basic` | Auth provider: `basic` (local only), `self-hosted`, or `nous`. |
| `SHELBOX_REMOTE_MODE` | `local` | Managed by `./shelfbox remote`: `local`, `caddy`, or `tailscale`. |
| `COMPOSE_FILE` | unset | Written by remote modes as `compose.yaml:compose.<mode>.yaml`. |

The minimal supported values are in `.env.example`. Remote settings such as public URL,
edge subnet, TLS mode, and host UID/GID are written by `./shelfbox` when a
provider or remote profile is applied. Never commit `.env`.

## Providers

`basic` is the default local username/password provider. Non-loopback remote access requires
a real provider; `./shelfbox` refuses to enable a remote profile with `basic` only.

### Self-hosted OIDC

Use any standard OIDC provider (Keycloak, Authentik, Zitadel, Authelia, etc.). The issuer,
client ID, scopes, and optional clock-skew leeway are stored in Hermes configuration. A
confidential client secret is read from stdin and stored only in the Hermes volume's `.env`
as `HERMES_DASHBOARD_OIDC_CLIENT_SECRET` with mode `0600`; it is never stored in Shelfbox
`.env`, config files on the host, Compose output, argv, or logs.

```bash
printf '%s\n' "$OIDC_CLIENT_SECRET" | ./shelfbox provider set self-hosted \
  --issuer https://idp.example.com/realms/hermes \
  --client-id hermes-web \
  --client-secret-stdin
```

Use `--public-client` for a public PKCE client with no secret. The issuer must use `https://`
(plain `http://` is accepted only for loopback issuers). The OIDC callback URL is
`$SHELBOX_PUBLIC_URL/auth/callback` when a remote profile is active. Configure that URL in
your identity provider. Discovery is performed by Hermes; missing or invalid provider
configuration causes Hermes to refuse the gated listener with an actionable error.

### Nous Portal OAuth

Authenticate the Hermes volume with Nous Portal first (for example with
`docker compose -f compose.yaml run --rm hermes hermes auth add nous`), then register the
Webapp client:

```bash
./shelfbox provider set nous --public-url https://hermes.example.com
```

This runs `hermes webapp register --public-url ...` inside the Hermes image, stores the
owner-only registration under the Hermes home (`webapp/sign-in-registration.json`), and
records the non-secret client ID in Hermes configuration. Registration requires an
authenticated Nous Portal session; failure rolls back provider changes.

Switch providers with `./shelfbox provider set ...`; switching back to `basic` is allowed
only in local mode. `./shelfbox provider show` and `./shelfbox status` show the configured
provider without printing secrets. `./shelfbox doctor` verifies the expected provider is
configured and enabled, and the running `/api/status` reports the expected provider with
the auth gate active.

## Remote access profiles

Remote profiles are opt-in Compose overrides activated through `COMPOSE_FILE` in `.env`.
The default `compose.yaml` and local loopback Webapp port remain unchanged; `9120`/`8642`
are never published on a public interface.

### Caddy HTTPS profile

Enable after configuring a real provider:

```bash
./shelfbox provider set self-hosted --issuer https://idp.example.com/realms/hermes --client-id hermes-web
./shelfbox remote caddy --domain hermes.example.com --email admin@example.com
```

This profile:

- Publishes Caddy on host ports `80/tcp` and `443/tcp` and redirects HTTP to HTTPS.
- Runs Caddy pinned to `caddy:2.11.9-alpine` by digest as the host UID/GID with
  `cap_drop: ALL`, only `NET_BIND_SERVICE`, `no-new-privileges`, a read-only root filesystem,
  disabled admin API, and owner-only generated files under `.shelbox/caddy/`.
- Creates a bounded internal `edge` network (auto-selects the first free /24 starting at
  `172.30.0.0/24`; override with `--subnet`, /24–/29 private IPv4) with an edge-only
  `hermes-edge` network alias and no fixed container IP addresses. Use `--subnet
  <unused-private-cidr>` on a host where existing Docker/host/VPN networks conflict.
- Proxies only via the edge-only `hermes-edge:9120` alias, so `X-Forwarded-*` traffic comes
  from the bounded edge network, not from the default Docker bridge.
- Writes `webapp.public_url=https://<domain>[:https-port]` and a bounded
  `dashboard.trusted_proxies` entry for the edge subnet CIDR in Hermes configuration.
- Preflights domain syntax, selected host ports, TLS files, and validates the generated
  Caddyfile with the pinned Caddy image before changing configuration.
- Supports `--http-port`/`--https-port` (written to `SHELBOX_CADDY_HTTP_PORT`/
  `SHELBOX_CADDY_HTTPS_PORT`) for provided/internal TLS when 80/443 are used by another
  service or another user. Let's Encrypt mode requires 80/443. `SHELBOX_CADDY_IMAGE` may
  override the pinned Caddy image; keep digest pinning when overriding.
- Keeps the local loopback Webapp port available for local administration/SSH fallback.

TLS modes:

- `--tls letsencrypt` (default): Caddy obtains certificates automatically (optional
  `--email`; optional `--acme-ca URL` for another ACME directory, e.g. a private/test CA
  with ACME support).
- `--tls provided --cert-file cert.pem --key-file key.pem`: copies the provided PEM
  certificate/key into the owner-only Shelfbox directory and uses it in Caddy. The CA or
  full chain must be in the certificate file; clients must trust that CA.
- `--tls internal`: Caddy's internal CA. Useful for local testing; browsers will not trust
  it until you install Caddy's root CA.

Testing with `sslip.io`-style DNS (Let's Encrypt mode): point a name such as
`hermes.<your-public-ip-with-dashes>.sslip.io` at the host, ensure inbound 80/443 and DNS
are reachable, then run `./shelfbox remote caddy --domain hermes.<ip>.sslip.io --email you@example.com`.
A fully local smoke test can use `--tls internal`:

```bash
./shelfbox remote caddy --domain hermes.test --tls internal
curl -k --resolve hermes.test:443:127.0.0.1 https://hermes.test/api/health
```

### Tailscale Serve profile

Tailscale Serve exposes the Webapp only on your private tailnet. There is no Funnel/public
ingress. The sidecar needs TUN mode and `/dev/net/tun`; it runs pinned
`tailscale/tailscale:stable` by digest with `cap_drop: ALL` and explicit `NET_ADMIN` plus
`DAC_READ_SEARCH` (to read the owner-only serve configuration), `no-new-privileges`, and
host loopback Webapp publication only. `SHELBOX_TAILSCALE_IMAGE` may override the pinned
image; keep digest pinning when overriding.

```bash
printf '%s\n' "$TS_AUTHKEY" | ./shelfbox remote tailscale \
  --hostname hermes \
  --public-url https://hermes.<tailnet>.ts.net \
  --auth-key-stdin
```

Auth keys are validated, never passed in argv or environment values, and written through a
profile-gated helper service into the Docker `tailscale-state` volume (`/var/lib/tailscale/authkey`,
mode `0600`). The generated `serve.json` enables HTTPS TCP/443 with a Proxy handler to
`http://hermes-edge:9120` (the edge-only bounded alias), omits `AllowFunnel`, and is owner-only. `TS_HOSTNAME`, `TS_ACCEPT_DNS=false`,
`TS_USERSPACE=false`, and `TS_AUTH_ONCE=true` are set explicitly. If authentication fails,
Shelfbox rolls back configuration and removes the generated auth-key volume. The public URL
hostname must start with the Tailscale hostname label.

Security tradeoff: `NET_ADMIN` and TUN access let the Tailscale sidecar manage a network
interface inside its own container namespace. This is an explicit opt-in privilege increase
over the default Shelfbox hardening and should be reviewed before use on shared hosts.
The sidecar never receives Docker socket access and never runs privileged or with host
networking. `./shelfbox doctor` checks capabilities, serve config, published ports, and
trusted proxy bounds.

### Return to local mode

```bash
./shelfbox remote local
```

Stops proxy/sidecar services, restores loopback-only local operation, clears
`webapp.public_url` and `dashboard.trusted_proxies`, removes generated `.shelbox/` files,
and removes Tailscale state/auth-key volume when leaving Tailscale mode. Provider selection
is preserved (use `./shelfbox provider set basic` for local username/password sign-in).

## Lifecycle

Use `./shelfbox` from the project directory:

| Command | Purpose |
|---|---|
| `./shelfbox status` | image pin, container state/health, URL, provider, remote mode, public URL, trusted proxies, proxy container, volume, latest backup |
| `./shelfbox doctor [--quiet]` | check hardening, container health/restarts, loopback/public listeners, logs `0700`, provider, public URL, trusted proxies, remote config/files, Webapp auth gate, backups, disk |
| `./shelfbox provider show` | show configured provider and non-secret status |
| `./shelfbox provider set basic` | local-only username/password provider |
| `./shelfbox provider set self-hosted ...` | configure self-hosted OIDC (secret via stdin) |
| `./shelfbox provider set nous --public-url URL` | register and configure Nous Portal OAuth |
| `./shelfbox remote show` | show remote mode and generated settings |
| `./shelfbox remote caddy ...` | enable Caddy HTTPS profile (Let's Encrypt/provided/internal TLS) |
| `./shelfbox remote tailscale ...` | enable Tailscale Serve tailnet profile |
| `./shelfbox remote local` | disable remote profiles and restore local defaults |
| `./shelfbox logs [-f] [--tail N]` | show container logs |
| `./shelfbox start` / `stop` / `restart` | control the service and verify health |
| `./shelfbox backup [--note TEXT] [--keep N]` | stop, archive `/opt/data` with manifest + SHA-256 sidecar, prune old regular backups, restart and verify |
| `./shelfbox restore <archive>` | validate archive, keep pre-restore safety copy, restore data, verify health, roll back on failure |
| `./shelfbox update --check [--ref REF]` | read-only: compare current pin with explicit ref or newest stable official release |
| `./shelfbox update --latest` | resolve newest stable official tag to multi-arch digest, pin it, back up, apply, verify, roll back on failure |
| `./shelfbox update --apply <ref>` | apply an explicit digest-pinned official image |
| `./shelfbox uninstall [--purge] [--yes]` | remove container/network; keep data volume/backups unless purged with typed confirmation |

Direct Compose commands still work (active remote overrides are selected by `COMPOSE_FILE`
in `.env`):

```bash
docker compose logs -f hermes   # follow logs (add caddy or tailscale for sidecars)
docker compose stop hermes      # stop the service
docker compose start hermes     # start it again
docker compose down             # remove container and network; keep data volume
docker compose down -v          # destructive: delete container, Hermes data, and tailscale-state
```

`docker compose down -v` deletes all Hermes state, including Webapp credentials, provider
keys, OIDC client secret, sessions, and workspace data (and `tailscale-state` when the
Tailscale profile is active); use `./shelfbox backup` first. `./shelfbox uninstall --purge`
also removes generated `.shelbox/` files and the Tailscale state/auth-key volume; without
`--purge`, generated remote files and `tailscale-state` are kept alongside the data volume
and backups.
`./shelfbox backup` stops the service for consistency because Hermes state includes a
SQLite database. Backups live under `./backups/` (`0700`; archives and sidecars `0600`) and
contain secrets — treat them as sensitive. Keep the newest 7 regular backups by default
(`--keep N`; `--keep 0` keeps all); pre-update and pre-restore safety archives are retained.
Remote backups archive the Hermes data volume only; Caddy certificate/account data and
Tailscale node state/auth key are not included. Re-run `./shelfbox remote ...` after
restoring to a new host where needed.

Updates never follow a floating tag at runtime. `./shelfbox update --check` without `--ref`
resolves the newest stable official `vX.Y.Z` release to a digest; `--latest` pins that exact
digest before pulling, stops, takes a pre-update backup, rewrites `.env` (`HERMES_IMAGE`),
recreates, verifies, and restores the old `.env` + image + data on failure. Existing
installations are never moved to a new default pin unless you run the update. New installs
keep using the digest pinned in `.env.example`/`compose.yaml`; bump those only after
verifying a release.

## Scope and limitations

Phase 2 targets one Linux host and one Shelfbox instance per directory:

- Default install remains loopback-only with basic auth and SSH-tunnel guidance.
- No direct inbound firewall automation, port forwarding, multi-user accounts, desktop/mobile
  app source, custom image, systemd timers, automatic scheduled updates, or messaging bots.
- No browser-based installer; the terminal installer is the entry point.
- Each copied project directory is a separate Compose project and data volume. Use a
  distinct `.env` port (and distinct edge subnet/public domain) for each instance.
- The official image's first-run setup remains available through the Webapp. Advanced
  provider-related secrets belong in the Webapp or Hermes configuration, not `.env`.
- Rollback restores the pre-update archive, so data written after a successful upgrade is
  lost if you roll back manually later; take a fresh backup first.
- Remote profiles change `.env`, Hermes configuration, and generated `.shelbox/` files with
  automatic rollback on apply/verify failure. `doctor` fails closed on public `9120`/`8642`
  listeners, unbounded trusted proxies, or invalid provider/public-URL combinations.

## Tests

Unit tests (no Docker needed) cover CLI helpers, validators, provider policy, secret
non-leakage, Caddy/Tailscale generation, remote file permissions, listener detection, and
archive/update/restore guards:

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

`tests/smoke.sh` copies deployment files to a temporary run directory, tests fresh install,
auth enforcement and sign-in, secret non-leakage, restart and Compose recreation persistence,
installer reruns, preflight failures, Phase 1 CLI status/doctor/backup/restore/tamper/update-check,
and Phase 2 provider switching and secret non-leakage. Optional remote smoke checks can be
enabled with `SHELFBOX_SMOKE_REMOTE=1` when host ports 80/443 are free. It needs Docker access
plus `curl` and `python3`.

```bash
SHELFBOX_TEST_ROOT=/home/ubuntu/docker tests/smoke.sh
```

The test root defaults to `${TMPDIR:-/tmp}/shelfbox-tests`. Containers, networks, and volumes
created by the test are removed afterward. Logs are retained under `$SHELFBOX_TEST_ROOT/logs/`.

## References

- [Hermes Agent Docker setup](https://hermesagent.com/docs/user-guide/docker)
- [Hermes Agent releases](https://github.com/NousResearch/hermes-agent/releases)
- [Webapp authentication](https://hermesagent.com/docs/user-guide/features/webapp-auth)
