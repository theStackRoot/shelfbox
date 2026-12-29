# First run

After `./install.sh` finishes, Shelfbox prints the loopback Webapp URL, normally `http://127.0.0.1:9120`.

On first install, terminal setup prompts for the initial Webapp username and hidden password. To set those first credentials through a temporary local browser page instead, run `./install.sh --browser`. The one-time page binds only `127.0.0.1` on an ephemeral port, requires its one-time token plus Origin and CSRF checks, closes on completion or timeout, and redirects to the official Webapp after saving credentials. It performs no management actions and is not a dashboard. Terminal setup remains the default and works as the fallback.

## Sign in to the Webapp

1. Open `http://127.0.0.1:9120` in a browser on the host, or use an SSH tunnel from your workstation.
2. Sign in with the Webapp credentials created by the installer.
3. Complete model provider and model setup in the Webapp.
4. Create profiles, configure agents, messaging, skills, and plugins in the Webapp.

Shelfbox does not duplicate Hermes onboarding. The official Hermes Webapp owns model setup, profiles, agents, channels, plugins, and application-level backup/import.

## Local access over SSH

The default deployment publishes the Webapp only on `127.0.0.1`. To access it from another machine without enabling a remote profile:

```bash
ssh -L 9120:127.0.0.1:9120 user@your-host
```

Then open `http://127.0.0.1:9120` locally. Keep basic auth for this local/SSH-tunnel workflow.

## Remote access

Choose a real authentication provider before enabling remote access:

```bash
./shelfbox provider set self-hosted \
  --issuer https://idp.example.com/realms/hermes \
  --client-id hermes-web

./shelfbox provider set nous --public-url https://hermes.example.com
```

Then enable one remote profile:

```bash
./shelfbox remote caddy --domain hermes.example.com --email admin@example.com
# or
printf '%s\n' "$TS_AUTHKEY" | ./shelfbox remote tailscale \
  --hostname hermes \
  --public-url https://hermes.<tailnet>.ts.net \
  --auth-key-stdin
```

Basic auth is rejected for remote profiles. See [remote-access.md](remote-access.md) for the full security model.

## What Hermes owns

Hermes is single-owner at the application layer: every account that signs in acts as the owner. Use one owner account, and for self-hosted OIDC restrict the identity-provider application to that owner account.

The Hermes data volume also stores provider keys, OAuth registrations, sessions, and workspace data. Back it up with `./shelfbox backup`; never commit or copy it into version control.

## Health check

```bash
./shelfbox status
./shelfbox doctor
```

`status` shows the Shelfbox version separately from the pinned Hermes image. `doctor` checks support-matrix versions, container hardening, exposure, provider state, remote configuration, backups, and disk.
