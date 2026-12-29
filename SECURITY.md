# Security policy

## Supported versions

Shelfbox is versioned independently of the pinned Hermes image. Security fixes are provided for the latest released minor version and its patches.

| Shelfbox version | Supported |
| --- | --- |
| `0.1.x` | Yes |
| Older or untagged checkouts | No |

The pinned Hermes image and optional Caddy/Tailscale images are third-party projects. Report vulnerabilities in those projects to their maintainers as well.

## Reporting a vulnerability

Report suspected vulnerabilities privately through GitHub Security Advisories:

https://github.com/theStackRoot/shelfbox/security/advisories/new

Do not open a public issue for a vulnerability. Include:

- Shelfbox version from `./shelfbox --version` and Hermes image pin from `./shelfbox status`.
- Host architecture and Docker/Compose versions.
- Deployment mode (`local`, `caddy`, or `tailscale`) and provider without secrets.
- Clear reproduction steps and impact.
- Whether the issue involves secrets, remote access, backups, rollback, or file permissions.
- Any suggested fix.

Never include passwords, `.env`, backup archives, private keys, auth keys, OAuth registrations, or personal data in a report. Redact logs before sharing.

Reports are reviewed and handled on a best-effort basis. Confirmed issues are fixed in a patch or minor release and described in `CHANGELOG.md` without exposing exploitation details prematurely.

## Security model and scope

- **Single owner:** Anyone who signs in to the Hermes Webapp controls the agent, its tools, credentials, and workspace. Shelfbox has no multi-user isolation. Self-hosted OIDC deployments must restrict the IdP application to the owner.
- **Docker access is root-equivalent:** Membership in the `docker` group or access to the Docker socket is privileged host access. Do not give it to untrusted users.
- **Remote access:** Basic auth is local-only. Remote profiles require self-hosted OIDC or Nous Portal OAuth. Public Hermes ports, Tailscale Funnel, wildcard trusted proxies, and the deprecated `9119` dashboard are unsupported.
- **Backups and state:** Backups, `.env`, `.shelbox/`, and the Hermes data volume contain secrets and user data. Backups are unencrypted by default. Protect, encrypt, and copy them securely.
- **Secrets handling:** Shelfbox must not pass secrets in command arguments, logs, Compose output, or host `.env`; passwords use standard input. Known secret values and secret-shaped patterns are redacted from command errors and local diagnostics. If you find a secret leak, treat it as a security issue and rotate the exposed credential.
- **Diagnostics:** `./shelfbox diagnostics` writes a local owner-only archive and never uploads it. Log excerpts require explicit `--logs` opt-in because container and Hermes logs may contain user data. Review archives before sharing.
- **Release integrity:** Production installs should use verified release archives with checksum verification and, where available, GitHub build provenance. Untagged branches and custom images are unsupported. Release metadata must hash every managed archive file, and release upgrade rejects missing or extra hashes.
- **Supply chain:** CI runs Gitleaks, Trivy filesystem and secret scans, shell syntax/lint checks, workflow lint with actionlint, unit and compatibility tests, and Docker smoke tests on both architectures. Dependabot checks pinned GitHub Actions weekly; major action updates still require review against the release checklist.

Third-party vulnerabilities in Hermes Agent, Caddy, Tailscale, Docker, or the host operating system are generally outside Shelfbox's code scope, but report them if Shelfbox's configuration or documentation makes them worse.

## Hardening checklist

- Keep the default loopback Webapp binding unless remote access is required.
- Use SSH tunnels for local remote use; use OIDC or Nous Portal with Caddy/Tailscale for remote access.
- Restrict OIDC access to the owner account.
- Keep `.env`, backups, `.shelbox/`, and generated files owner-only (`0600`/`0700`).
- Run `./shelfbox doctor` after changes and verify backup restores.
- Keep Shelfbox, Hermes image pins, and host Docker up to date through explicit verified updates.
