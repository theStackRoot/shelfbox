# Product contract

Shelfbox is a Linux server product for one Hermes Agent deployment per host directory, with local Docker Desktop support on macOS. It is operated through the terminal CLI and the official Hermes Webapp. Shelfbox does not replace Hermes application features.

## Product scope

Shelfbox provides the host wrapper around the official Hermes Docker image:

- Verified release distribution and versioning.
- Normal-user installation and lifecycle commands.
- Loopback-first Webapp exposure and real-provider remote profiles.
- Host-level backup, restore, update, and recovery workflows.
- Local health checks and documentation, with no telemetry or automatic upload.

Shelfbox does not provide model setup, agents, profiles, messaging channels, plugins, or user accounts. Those remain Hermes features. The official Hermes Webapp is the only browser interface for daily use.

## Runtime architecture

- One Shelfbox instance is one project directory, one Hermes container, and one named Docker volume.
- Hermes state lives in the named volume mounted at `/opt/data`. Official Hermes documentation requires a native named volume for SQLite WAL safety.
- `/opt/hermes` is immutable. Shelfbox does not write into the image filesystem.
- The official image entrypoint and s6 supervision are preserved. Service configuration does not override the entrypoint.
- The runtime user is the image's `hermes` user (UID 10000). File ownership and permissions in `/opt/data` matter.
- Multiple Hermes profiles live inside that one container. Never run a second gateway container against the same `/opt/data` volume.
- The Webapp listens on container port `9120`. The deprecated `9119` dashboard is unsupported.
- The default deployment publishes the Webapp only on host loopback. Remote access is opt-in and uses a separate edge proxy or tunnel container.

## File ownership

| Class | Paths | Ownership and rules |
| --- | --- | --- |
| Release-managed | `shelfbox`, `install.sh`, `compose*.yaml`, `.env.example`, `VERSION`, release metadata, `LICENSE`, `CHANGELOG.md`, `SECURITY.md`, `README.md`, `docs/` | Replaced only by verified Shelfbox releases. Do not edit for local configuration. `get.sh` is the source-repository release bootstrapper and is not installed into project state. |
| Generated | `.shelbox/` | Owner-only generated Caddy/Tailscale configuration, transaction recovery files, monitor state, and operational state. Recreated or updated by lifecycle and remote commands. |
| Runtime lock | `.shelfbox.lock` | Owner-only non-blocking OS file lock per project. The OS releases it automatically when the process exits or crashes; it is not a PID file. |
| Release baseline | `.shelfbox-release.json` | Owner-only installed managed-file hashes used to refuse ambiguous local modifications before a Shelfbox release upgrade. |
| Diagnostics | `diagnostics/` | Owner-only local support archives. Excluded from version control and never uploaded automatically. |
| User-owned | `.env`, `backups/`, Hermes data volume, `hooks/`, user-added files | Never overwritten by a Shelfbox release upgrade. Keep private copies of `.env` for disaster recovery. `hooks/notify.sh` is optional and executable. |
| Hermes-owned | Contents of the `/opt/data` volume | `.env`, `config.yaml`, sessions, memories, skills, plugins, logs, credentials, and registration files. Shelfbox changes only the fields it owns through public interfaces. |

Backups are sensitive. `.env`, `.shelbox/`, backups, the Hermes volume, and generated configuration must remain owner-readable only.

## Versioning and compatibility

Shelfbox has one version source: the `VERSION` file at the release root. `./shelfbox --version` and `./install.sh --version` report it. The Shelfbox version is independent of the pinned Hermes image version. A Shelfbox release upgrade must never silently change an existing installation's `HERMES_IMAGE` pin.

Release tags are `vX.Y.Z` matching `VERSION`. Patch releases fix defects and security issues; minor releases add compatible features; major releases may change state formats or interfaces. Broken releases are superseded by a patch release and are not silently removed.

### Deployment state compatibility

- The `.env` key `SHELBOX_STATE_VERSION` identifies the deployment state format.
- This release supports `SHELBOX_STATE_VERSION=1`.
- A missing key is legacy state from the current pre-release layout and is treated as version 1.
- Unknown user settings and comments in `.env` are preserved by Shelfbox commands. Fields owned by Shelfbox are updated in place.
- An unreadable or future state version is rejected before commands mutate deployment state. The error tells the operator to upgrade Shelfbox or restore a compatible `.env`.
- Generated files under `.shelbox/` are owner-only and tied to the deployment state version. They are not a substitute for a backup archive.

### Hermes image compatibility

The default pin in `.env.example` and `compose.yaml` changes only in a Shelfbox release after compatibility tests pass. Existing installations keep their current pin until the operator runs an explicit update. `./shelfbox update --apply <ref>` or `--latest` changes the pin only after verification; failed updates restore the previous pin and data snapshot where possible. See [upgrades.md](upgrades.md).

## Threat model and security boundaries

Shelfbox targets one trusted owner on one Linux host or one macOS host with Docker Desktop. Remote Caddy and Tailscale profiles target a Linux host; Tailscale requires `/dev/net/tun`.

- **Single owner:** Anyone who signs in to Hermes controls the agent, tools, credentials, and data. There are no Shelfbox user accounts or per-user roles. Self-hosted OIDC must restrict access at the identity provider to the owner; otherwise multiple IdP accounts may act as owner.
- **Docker is privileged:** Access to the Docker daemon or the `docker` group is equivalent to root on the host. Treat Docker access as privileged administration.
- **Local basic auth:** Basic username/password auth is for loopback-only use. It is discouraged for remote access and must not be exposed to the public internet.
- **Remote authentication:** Non-loopback Webapp exposure requires self-hosted OIDC or Nous Portal OAuth. Hermes fails closed when the Webapp gate lacks a usable provider.
- **Reverse proxy trust:** Only the dedicated bounded edge subnet may be trusted in `dashboard.trusted_proxies`. Never use wildcard proxies or publish `9120`/`8642` directly.
- **Tailscale Serve:** Serve is tailnet-only. Funnel is unsupported. The node hostname is visible in Certificate Transparency logs.
- **Secrets:** Credentials are stored in the Hermes data volume or owner-only generated files. Secrets are never passed in command arguments, `.env` on the host, Compose output, logs, or diagnostics. Passwords are passed to official commands on standard input.
- **Backups:** Host backups contain secrets and user data. They are unencrypted by default. Protect, encrypt externally if required, and store offsite copies accordingly.
- **Host services:** Shelfbox requires no root install, host package changes, systemd unit, or permanent daemon. Scheduler recipes use the operator's own user-level tools (systemd on Linux or launchd/cron on macOS).

## Non-goals

- Desktop or mobile applications, Electron wrappers, a permanent Shelfbox dashboard, or a bundled web console. The macOS path is Docker Desktop plus the same CLI and Webapp; Shelfbox ships no native macOS app.
- Duplicating Hermes authentication, onboarding, model setup, profiles, agents, messaging, plugins, or app-level backup/import.
- Supporting the deprecated `9119` dashboard or its legacy configuration keys.
- Multi-user accounts, role-based access, tenant isolation, or per-profile containers.
- Basic auth for remote or public exposure, public Hermes ports, Tailscale Funnel, automatic firewall changes, or hosted multi-tenant operation.
- Custom Hermes images, root installers, mandatory systemd, host bind mounts for Hermes data, or host-global `/opt/shelfbox` state.
- Telemetry, push relays, cloud key custody, automatic image/code upgrades enabled by default, or bundled offsite backup storage.
- Built-in backup encryption or secret-manager custody until key ownership and recovery are defined as a separate product requirement.
