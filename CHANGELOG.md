# Changelog

All notable changes to Shelfbox are documented in this file. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Shelfbox uses semantic versioning for its own release, independent of the pinned Hermes Agent image.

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

### Changed

- Product naming standardized as Shelfbox in user-facing CLI, installer, documentation, and error messages.
- Removed internal project phase labels and pre-release naming from user-facing documentation and installer help.
- `.env.example` documents the deployment state version and keeps the existing digest-pinned Hermes `v1.0.8` default.
- `backups/`, `.shelbox/`, `dist/`, and runtime files remain ignored by git.

### Notes

- The default Hermes image pin remains `v1.0.8` in this release; compatibility tests also exercise `v1.1.2`. Pin changes remain explicit and host-side.
- Shelfbox image updates remain separate from Shelfbox release installation.

[0.1.0]: https://github.com/theStackRoot/shelfbox/releases/tag/v0.1.0
