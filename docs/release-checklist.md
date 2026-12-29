# Release checklist

A Shelfbox release is built from a clean commit tagged `vX.Y.Z` matching `VERSION`. The release workflow must fail before publication if any gate fails.

## Before tagging

- [ ] `VERSION` contains strict `X.Y.Z`; release notes for that version exist in `CHANGELOG.md`.
- [ ] `README.md`, `docs/`, and `SECURITY.md` describe only supported behaviour and contain no internal phase labels.
- [ ] Default Hermes image pin in `.env.example` and `compose.yaml` matches and is digest-pinned. Any pin move has passed compatibility, install, upgrade, migration, and rollback checks on `amd64` and `arm64`.
- [ ] `docs/support-matrix.md` matches tested runner images and minimum tool versions.
- [ ] Unit tests pass on minimum and current supported Python versions, including macOS syntax/unit coverage.
- [ ] `get.sh` passes checksum, path-safety, fresh install, and existing-install upgrade tests against the release archive layout.
- [ ] Shell syntax checks, Python compile checks, and release-build smoke checks pass.
- [ ] Docker smoke tests pass on Linux `amd64` and `arm64`, including install, lifecycle, auth enforcement, backup, restore, tamper rejection, failed-update safety, provider flows, and remote profiles. Unit tests cover update success, rollback, and incomplete-rollback reporting.
- [ ] Public-command compatibility tests pass against every supported Hermes image pin and current stable release.
- [ ] Secret scanning and high-severity configuration/dependency scan pass.
- [ ] Release notes list user-visible changes, migration notes, security fixes, and known limitations.

## Build and verify the package

Before tagging, run the full CI workflow manually with `workflow_dispatch` on the release commit and verify `scripts/verify-release-build.sh` passes locally.

1. Push tag `vX.Y.Z` at the release commit.
2. Confirm the release workflow checks out the tag checkout cleanly, runs tests and scans, and builds the artifact with `scripts/build-release.py`.
3. Confirm the build refuses dirty trees, mismatched tags, missing changelog sections, unpinned images, or detected secrets.
4. Verify the produced files:
   - `shelfbox-vX.Y.Z.tar.gz` — runtime, installer, Compose files, `.env.example`, `VERSION`, `RELEASE.json`, `sbom.cdx.json`, license, README, SECURITY, CHANGELOG, docs.
   - `shelfbox-vX.Y.Z.tar.gz.sha256` — archive checksum.
   - `shelfbox-vX.Y.Z.release-notes.md` — release notes.
   - `shelfbox-vX.Y.Z.sbom.cdx.json` — CycloneDX SBOM with pinned Hermes, Caddy, and Tailscale digests.
   - `shelfbox-vX.Y.Z.release.json` — release metadata.
   - `SHA256SUMS` — checksums for release assets.
5. Run `sha256sum -c SHA256SUMS`.
6. Run `gh attestation verify` against the GitHub build provenance attestation.
7. Extract the archive in a clean directory and verify `./shelfbox --version` and `./install.sh --version` report the release version.

## Release-candidate validation

Validate the packaged release, not only the source checkout:

- [ ] Verify checksum and provenance, extract archive, and record archive SHA-256.
- [ ] Run `./install.sh --help`, `./install.sh --version`, and preflight on a clean supported host.
- [ ] Perform a clean install on Linux `amd64` and `arm64`; reach Webapp `9120`, sign in, verify auth rejection.
- [ ] Test upgrade from the previous release without changing `.env`, credentials, provider, remote settings, backups, or data volume.
- [ ] Test `./shelfbox backup`, restore, and new-host recovery steps; verify only one gateway mounts the volume.
- [ ] Test `./shelfbox release upgrade` with a verified release archive, local-modification refusal, and rollback; verify `.env`, backups, remote state, data volume, and Hermes pin are preserved.
- [ ] Test Caddy and Tailscale remote profiles where available; verify bounded proxies and no Funnel/public Hermes ports.
- [ ] Check `status --json`, `doctor --json`, and `diagnostics` output for redaction, schema stability, and secret leakage on failure paths.
- [ ] Confirm docs links resolve and installation commands use the actual artifact names.

## Publish

- [ ] Publish release notes, archive, checksums, SBOM, metadata, and provenance attestations together.
- [ ] Do not silently replace or delete a published artifact. Supersede broken releases with a patch release and document the rollback.
- [ ] Keep previous release archives available so operators can pin or return to a known-good release.
- [ ] Update support/security policy when the supported version range changes.
