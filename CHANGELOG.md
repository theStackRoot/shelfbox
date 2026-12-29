# Changelog

All notable changes to Shelfbox are documented in this file. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Shelfbox uses semantic versioning for its own release, independent of the pinned Hermes Agent image.

## [Unreleased]

### Added

- `get.sh` one-command release bootstrapper for Linux and macOS: downloads the latest stable GitHub release, verifies SHA-256 and archive members, supports pinned versions and install directories, optional `gh attestation verify`, and upgrades existing installations through `release upgrade`.
- macOS Docker Desktop support for local loopback deployments, with Docker Desktop CLI path handling and Linux-host requirement retained for Tailscale remote profiles.
- `./shelfbox monitor` for scheduled health monitoring with state-change notifications, owner-only state under `.shelbox/monitor-state.json`, and an optional executable `hooks/notify.sh` alert hook.
- User-level systemd timer examples for monitoring alongside backups, plus production monitoring, alert, and production-readiness documentation.

### Changed

- Backup, restore, and Hermes image update commands refuse before changing service state when less than 2 GiB of disk space remains.
- Pre-update and pre-restore safety archives keep the newest three per kind instead of accumulating without bound.
- `doctor` validates the latest backup checksum sidecar format; full digest verification remains part of restore.
- Release upgrade metadata must hash every managed archive file and rejects missing or extra hashes.
- Unit tests that need the Docker Compose CLI skip cleanly when Docker is unavailable, allowing the macOS platform-independent unit suite to run in CI.
- CI can be run manually with `workflow_dispatch`; added actionlint workflow, Dependabot for GitHub Actions, and a pull-request checklist.

## [0.1.0] - 2026-12-29

### Added

- Product contract, support matrix, file-ownership rules, and explicit non-goals.
- Single `VERSION` source used by `./shelfbox --version` and `./install.sh --version`.
- Deployment state format version `SHELBOX_STATE_VERSION=1` with legacy `.env` acceptance and future-version rejection in CLI and installer.
- Support-matrix preflight in the installer for Docker Engine `24.0.0+`, Compose `2.21.0+`, and Python `3.10+`; doctor reports product, Python, Docker, and Compose versions.
- Deterministic release builder that requires a clean tagged checkout, runs unit tests, scans release inputs for secrets, builds a versioned archive with release metadata and CycloneDX SBOM, and writes SHA-256 checksums, release notes, and checksum manifest.
- CI workflow for unit tests, syntax checks, secret/config scanning, public Hermes command compatibility, release package verification, and Docker smoke tests on Linux `amd64` and `arm64`.
- Tag-driven release workflow with build provenance attestation.
- Product documentation: installation, first run, daily operations, upgrades, backup and recovery, remote access, troubleshooting, support matrix, product contract, and release checklist.
- Security policy and private vulnerability reporting process.
- Single lifecycle owner with a thin `install.sh` delegating to the Python CLI and one helper resolving effective `COMPOSE_FILE` profiles.
- Owner-only non-blocking per-project mutation lock, transactional state snapshots, verified rollback, retained recovery artifacts, and truthful incomplete-rollback reporting.
- Public-Hermes-only configuration changes (`config get/set/unset`, `webapp password --username ... --password-stdin`, `webapp register --public-url`), atomic `0600` volume `.env` writes, and stale auth env override cleanup.
- Resolved-Compose hardening, Webapp/auth-gate checks, bounded trusted-proxy checks, archive staging/manifest validation, and fail-closed exit `78` listener diagnosis.
- Optional one-time loopback browser handoff for first-run credentials with token, Origin, CSRF, timeout, and no-management-action boundaries.
- Semantic-version Hermes update selection, platform manifest and image identity verification, public-command image probes, pre-update snapshots, migration rollback warnings, and upgrade smoke coverage.
- Verified Shelfbox release upgrade command with managed-file modification checks, atomic replacement, reconciliation, and rollback preserving `.env`, data volume, and Hermes pin.
- Machine-readable `status --json` and `doctor --json` (schema v1), local redacted diagnostics bundles with opt-in logs, and secret redaction on error/diagnostic output.
- Support documentation for diagnostics, release verification/rollback, scheduler recipes, single-owner OIDC guidance, and recovery runbooks.

### Changed

- Product naming standardized as Shelfbox in user-facing CLI, installer, documentation, and error messages.
- Removed internal project phase labels and pre-release naming from user-facing documentation and installer help.
- `.env.example` documents the deployment state version and uses the tested digest-pinned Hermes `v1.1.2` default.
- `backups/`, `.shelbox/`, diagnostics output, runtime lock/manifest files, and `dist/` remain ignored by git.

### Notes

- New installs default to the tested stable Hermes `v1.1.2` digest; existing installations remain on their pins until explicitly updated. Compatibility tests exercise both `v1.0.8` and `v1.1.2`.
- Shelfbox image updates remain separate from Shelfbox release installation.

[0.1.0]: https://github.com/theStackRoot/shelfbox/releases/tag/v0.1.0
