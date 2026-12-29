# Troubleshooting

Start with local, read-only checks:

```bash
./shelfbox --version
./shelfbox status
./shelfbox doctor
./shelfbox logs --tail 100
```

Do not paste `.env`, backups, data-volume files, private keys, auth keys, or raw logs into public issues. Logs can contain user data and accidental secrets.

## Installation and preflight failures

- **Unsupported operating system or architecture:** Shelfbox supports Linux on `amd64` and `arm64` only.
- **Docker Engine/Compose version failure:** upgrade to Docker Engine `24.0.0` or newer with Compose plugin `2.21.0` or newer.
- **Python version failure:** install Python `3.10` or newer.
- **Docker daemon unreachable:** start Docker and verify the user can run `docker`. Membership in the `docker` group is privileged host access.
- **Docker Compose plugin missing:** install the Compose v2 plugin; the standalone v1 command is unsupported.
- **Missing Compose override:** fix `COMPOSE_FILE` in `.env` or restore the referenced `compose.<mode>.yaml` file.
- **Unsupported state version:** `.env` contains a `SHELBOX_STATE_VERSION` this Shelfbox release does not understand. Upgrade Shelfbox or restore a compatible `.env`; older files without the key are treated as version 1.
- **Loopback port in use:** stop the conflicting process or set a free `HERMES_WEBAPP_PORT` in `.env` and rerun.
- **Missing Compose file:** run `install.sh` from the extracted release directory; do not move the script alone.

## Webapp unavailable or sign-in gate refused

1. Check `./shelfbox status` for container health and the expected provider.
2. Run `./shelfbox doctor` for auth gate, provider, remote configuration, and listener checks.
3. Read recent logs with `./shelfbox logs --tail 100`.
4. For a remote profile, verify the provider is configured and enabled, the public URL matches the proxy/tunnel URL, and the callback URL is configured at the identity provider.
5. If Hermes is running but the Webapp listener is refused, the sign-in gate failed closed. Check provider discovery/configuration and logs; do not expose port `9120` directly.
6. Remember that basic auth is rejected in remote modes. Select `self-hosted` or `nous` first.
7. The legacy `9119` dashboard is unsupported; use the Webapp on `9120`.

## Provider problems

- `provider set basic` fails while a remote profile is active. Return to local mode first with `./shelfbox remote local`.
- Self-hosted OIDC fails discovery or callback: confirm HTTPS issuer URL, client ID, client secret status, scopes include `openid`, and callback is `$SHELBOX_PUBLIC_URL/auth/callback`.
- Self-hosted OIDC admits another user: restrict the IdP application to the owner account. Hermes is single-owner and every signed-in account has owner control.
- Nous registration fails: authenticate the volume with Nous Portal first (`hermes auth add nous`), then rerun `provider set nous --public-url ...`.
- Restart Hermes after auth changes if login does not reflect them: `./shelfbox restart`.

## Caddy HTTPS problems

- Certificate issuance fails: ensure DNS points at the host, ports 80/443 are reachable for Let's Encrypt, and no other service uses them.
- Custom ports: use `--http-port`/`--https-port`; Let's Encrypt mode still requires 80/443.
- `--tls provided`: certificate file must contain a PEM certificate/chain; key must be a PEM private key and pair correctly.
- `--tls internal`: clients must trust Caddy's local root CA.
- Port conflict: choose unused ports or stop the conflicting service. Check `./shelfbox remote show` and `./shelfbox doctor`.
- Do not replace the edge upstream with the default-network `hermes` address; generated Caddy uses the bounded edge alias `hermes-edge:9120`.

## Tailscale Serve problems

- `/dev/net/tun` missing: enable TUN support on the host or use Caddy/SSH tunnel instead.
- Tailscale login/auth key failure: use a valid auth key via stdin, not argv; check sidecar logs; rerun the remote profile after fixing the key.
- Hostname mismatch: the public URL hostname label must match the requested Tailscale hostname.
- Public URL/CT logs: Serve names appear in Certificate Transparency logs. Funnel is intentionally unsupported.
- Returning to local mode removes generated Serve config and Tailscale state/auth-key volume; re-authenticating is required when enabling it again.

## Backup and restore failures

- **Checksum mismatch or malformed archive:** the archive was corrupted, modified, or not created by Shelfbox. Do not restore it. Use another verified archive.
- **Restore verification failure:** Shelfbox attempts to put previous data back. Keep the reported archive paths and logs, then verify `./shelfbox status` and `./shelfbox doctor`.
- **Missing data volume:** run `./install.sh` in a compatible directory first.
- **Disk space failure:** free space; `doctor` warns when free space is low.
- Backups contain secrets. Do not upload them. Restore only from trusted local files and never while another gateway uses the volume.

## Hermes image update and migration problems

- `hermes update` inside the container refuses Docker installs. Use host-side `./shelfbox update`.
- Update fails or health verification fails: Shelfbox attempts to restore the previous image pin and pre-update volume snapshot. If rollback is incomplete, keep the reported backup and recovery files and inspect logs.
- After a successful Hermes config migration, manually restoring the old snapshot discards changes made since the upgrade.
- If Docker reports an image platform mismatch, use an official digest that includes the host architecture.
- Do not manually move `HERMES_IMAGE` while the service is running; use `./shelfbox update --apply <ref>`.

## Support bundle guidance

Shelfbox has no automatic upload or telemetry. Collect only the minimum needed for support:

```bash
./shelfbox --version
./shelfbox status
./shelfbox doctor
```

Redact hostnames, public URLs, usernames, and any log lines containing personal or secret data before sharing. Never send `.env`, `backups/`, `.shelbox/` private keys, auth keys, or volume contents. Report security issues privately as described in `SECURITY.md`.
