# Support matrix

Shelfbox preflight checks the host before creating files, containers, volumes, or networks. Unsupported configurations fail with an actionable message.

## Supported hosts

| Component | Supported | Notes |
| --- | --- | --- |
| Operating system | Linux server; macOS with Docker Desktop | Local loopback operation is supported on both. Remote Caddy/Tailscale profiles are supported on Linux hosts; Tailscale needs Linux `/dev/net/tun`. Other operating systems are rejected. |
| CPU architecture | `amd64`, `arm64` | Other architectures are rejected. |
| Tested distribution | Ubuntu 24.04 LTS (`amd64`, `arm64`) | CI runs unit, release, compatibility, and Docker smoke checks on Linux runners; macOS runs syntax, bootstrap, macOS preflight, and platform-independent unit tests in CI (Docker Compose CLI resolution tests skip without Docker CLI). |
| Docker Engine | `24.0.0` or newer | Must be reachable by the installing user. |
| Docker Compose plugin | `2.21.0` or newer (`docker compose`) | The standalone `docker-compose` v1 command is unsupported. |
| Python | `3.10` or newer (`python3`) | Required for `get.sh`, `./shelfbox`, and tests. |
| Shell | Bash | Used by `install.sh` and test scripts. |
| Network tools | `curl` | Required by the installer. |
| Standard tools | GNU coreutils, util-linux, `awk`, `sed`, `tar`, `gzip` | Present on supported Linux distributions. |

Installation uses a normal user account with Docker access. On macOS, use Docker Desktop with Linux containers and Python 3.10 or newer; the Docker Engine and Compose version requirements apply to Docker Desktop. No root install, host package installation, systemd unit, or host-global `/opt/shelfbox` directory is used. Other Linux distributions may work but are not covered by the tested support matrix.

## Resource requirements

| Resource | Minimum | Recommended |
| --- | --- | --- |
| Disk free | 2 GiB (backup, update, and restore refuse below this before stopping service) | 5 GiB or more |
| Memory | 1 GB | 2–4 GB |
| CPU | 1 CPU | 2 CPUs or more |

The Hermes container is limited by default to 4 GB memory, 2 CPUs, 512 PIDs, 1 GB shared memory, and bounded log files. Outbound HTTPS access is required to pull images and check releases.

## Authentication and exposure support

| Mode | Support | Requirements |
| --- | --- | --- |
| Local loopback | Default | Basic auth or a configured provider; host `127.0.0.1` only. |
| SSH tunnel | Supported local access | Keep loopback default and forward port `9120` over SSH. |
| Caddy HTTPS | Opt-in remote profile | Real provider (`self-hosted` or `nous`); host ports 80/443 by default, or configured ports; TLS mode `letsencrypt`, `provided`, or `internal`. |
| Tailscale Serve | Opt-in remote profile | Real provider; `tailscale` sidecar with TUN mode and `/dev/net/tun`; private tailnet only; Funnel unsupported. |
| Basic auth remotely | Unsupported | Basic auth is local-only. |
| Public Hermes ports | Unsupported | Never publish `9120` or `8642` on a public interface. |
| Legacy dashboard `9119` | Unsupported | The official Webapp on `9120` is the only browser surface. |

For remote profiles, the container listens on `webapp.host: 0.0.0.0` and Hermes enforces its sign-in gate. `webapp.public_url` matters for OAuth callbacks and proxy-aware cookie behavior. Only the bounded edge subnet is listed in `dashboard.trusted_proxies`.

## Hermes image policy

Shelfbox runs the official `nousresearch/hermes-agent` image pinned as `vX.Y.Z@sha256:...`. The current default pin is the release recorded in `.env.example` and `compose.yaml`. Existing installations keep their own pin until an explicit update.

The compatibility CI job exercises the public Hermes command contract against both the previous supported pin `v1.0.8` and the current default pin `v1.1.2`:

- `hermes --version`
- `hermes webapp --help`, `hermes webapp password`, `hermes webapp register`
- `hermes config get`, `get --json/--raw`, `set`, and `unset`
- `hermes webapp --status`

Shelfbox supports only digest-pinned official images. Custom images, derived images, floating tags, and images that fail public-command or config-contract checks are unsupported.

## Supported remote images

The optional edge profiles use digest-pinned official images by default. `SHELBOX_CADDY_IMAGE` and `SHELBOX_TAILSCALE_IMAGE` may override them for testing, but overrides must remain digest-pinned. Caddy and Tailscale state stays outside the Hermes data volume backup.
