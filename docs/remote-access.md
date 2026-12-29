# Remote access and security model

Shelfbox is loopback-only by default. Enable remote access only after configuring a real authentication provider and reviewing the security model.

## Authentication providers

### Basic auth (local only)

`basic` is the default username/password provider. It is suitable only for loopback access or an SSH tunnel to the loopback port. Shelfbox refuses to enable Caddy or Tailscale remote profiles with basic auth. Never publish Hermes ports directly or expose basic auth to a network.

### Self-hosted OIDC

```bash
printf '%s\n' "$OIDC_CLIENT_SECRET" | ./shelfbox provider set self-hosted \
  --issuer https://idp.example.com/realms/hermes \
  --client-id hermes-web \
  --client-secret-stdin
```

Use `--public-client` for a public PKCE client with no secret. The issuer must use HTTPS except for loopback test issuers. The callback URL is `$SHELBOX_PUBLIC_URL/auth/callback` when a remote profile is active. The optional client secret is read from standard input and stored only in the Hermes volume's `/opt/data/.env` with mode `0600`; it is never stored in host `.env`, Compose output, command arguments, or logs.

Self-hosted OIDC configuration is stored through public Hermes configuration commands under the documented `dashboard.oauth.self_hosted` keys (issuer, client ID, scopes, and optional clock-skew leeway). The client secret stays only in the Hermes volume `/opt/data/.env` as `HERMES_DASHBOARD_OIDC_CLIENT_SECRET` with atomic `0600` writes. Switching providers removes stale auth environment overrides so no previous provider credential remains active. Hermes enforces a single owner model: it may admit multiple accounts from the IdP. **Restrict the OIDC application in your identity provider to the owner account.** Shelfbox adds no per-user accounts and cannot isolate users.

### Nous Portal OAuth

Authenticate the Hermes volume with Nous Portal first, for example:

```bash
docker compose -f compose.yaml run --rm hermes hermes auth add nous
```

Then register and select the Webapp client:

```bash
./shelfbox provider set nous --public-url https://hermes.example.com
```

This uses the public `hermes webapp register --public-url ...` command. Shelfbox reads the documented owner-only `webapp/sign-in-registration.json` registration file and does not duplicate Portal client fields into `config.yaml` or set `HERMES_DASHBOARD_OAUTH_CLIENT_ID`. Registration requires an authenticated Nous Portal session; failure rolls back provider changes. Nous Portal OAuth is the official recommended provider for remote access.

## Local access with SSH

Keep the default local profile and tunnel the loopback port:

```bash
ssh -L 9120:127.0.0.1:9120 user@host
```

This avoids exposing any host network listener while using basic auth.

## Caddy HTTPS profile

```bash
./shelfbox provider set self-hosted \
  --issuer https://idp.example.com/realms/hermes \
  --client-id hermes-web

./shelfbox remote caddy --domain hermes.example.com --email admin@example.com
```

The profile:

- Publishes Caddy on host ports `80/tcp` and `443/tcp` by default and redirects HTTP to HTTPS.
- Runs Caddy pinned by digest, as the host UID/GID, read-only root filesystem, all capabilities dropped except `NET_BIND_SERVICE`, no-new-privileges, and private files under `.shelbox/caddy/`.
- Creates a bounded internal `edge` network (first free private `/24` from `172.30.0.0/24`, or `--subnet` within `/24`–`/29`).
- Proxies only to the edge-only alias `hermes-edge:9120`; Hermes is not published publicly.
- Writes `webapp.public_url=https://<domain>[:https-port]` and a bounded `dashboard.trusted_proxies` entry for the edge subnet only.
- Keeps the loopback Webapp port available for local fallback.

TLS modes:

- `--tls letsencrypt` (default): automatic certificates; optional `--email` and `--acme-ca`.
- `--tls provided --cert-file cert.pem --key-file key.pem`: copies owner-only PEM material into `.shelbox/caddy/tls/`.
- `--tls internal`: Caddy internal CA for local testing; browsers do not trust it until its root is installed.

Use `--http-port`/`--https-port` for non-standard ports. Let's Encrypt requires ports 80/443. Do not point Caddy at `hermes:9120` on the default network; the edge alias is required to keep trusted proxy traffic bounded.

## Tailscale Serve profile

```bash
printf '%s\n' "$TS_AUTHKEY" | ./shelfbox remote tailscale \
  --hostname hermes \
  --public-url https://hermes.<tailnet>.ts.net \
  --auth-key-stdin
```

The profile:

- Runs a digest-pinned `tailscale/tailscale` sidecar in TUN mode with `/dev/net/tun`.
- Drops all capabilities and adds only `NET_ADMIN` and `DAC_READ_SEARCH`, plus no-new-privileges.
- Uses a private internal `edge` network and proxies Serve HTTPS to `http://hermes-edge:9120`.
- Enables Serve only on the private tailnet; Funnel is omitted and unsupported.
- Stores the auth key owner-only in the Tailscale state volume and removes it when returning to local mode.
- Keeps the Webapp on host loopback for fallback.

`NET_ADMIN` and TUN access are an explicit privilege increase over default hardening; review before using on shared hosts. The sidecar never gets Docker socket access, host networking, or privileged mode. The node hostname appears in Certificate Transparency logs.

## Webapp fail-closed behaviour

Inside the container, `webapp.host: 0.0.0.0` is required for a published host port or proxy sidecar. Any non-loopback host binding or public URL engages Hermes's sign-in gate. If the gate has no usable provider, Hermes keeps the gateway alive but refuses the Webapp listener. Confirm the provider configuration and check logs before exposing a new profile. Do not work around a refused listener by publishing the Hermes port directly or reverting to the deprecated dashboard.

## Return to local mode

```bash
./shelfbox remote local
```

Stops proxy/sidecar services, restores loopback-only operation, clears `webapp.public_url` and `dashboard.trusted_proxies`, removes generated `.shelbox/` files, and removes Tailscale state/auth-key volume when leaving Tailscale mode. The selected provider is preserved; switch to `basic` only if you intentionally return to local basic auth.
