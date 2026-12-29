# Upgrades

Shelfbox and Hermes have independent versions and upgrade paths. A Shelfbox release upgrade must not move an existing Hermes image pin. A Hermes image update must not replace Shelfbox files.

## Version reporting

```bash
./shelfbox --version
./install.sh --version
./shelfbox status
```

`VERSION` is the single source of the Shelfbox release version. The Hermes image pin comes from `HERMES_IMAGE` in `.env` and is displayed separately by `status`.

## Shelfbox release upgrades

The supported install input is a verified release archive from GitHub Releases. `./shelfbox update` is not a Shelfbox upgrade command.

Before upgrading Shelfbox:

1. Read `CHANGELOG.md` and the release notes.
2. Verify the new archive checksum, and provenance when available.
3. Take a Hermes data backup with `./shelfbox backup`.
4. Copy `.env`, `backups/`, and any `.shelbox/` files you need to recover safely.

For the product-foundation release line, adopting a newer release is a managed-file replacement:

1. Stop the service with `./shelfbox stop`.
2. Keep `.env`, `backups/`, `.shelbox/`, and the Docker data volume in place.
3. Replace only release-managed files (`shelfbox`, `install.sh`, `compose*.yaml`, `.env.example`, `VERSION`, release metadata, `LICENSE`, `README.md`, `CHANGELOG.md`, `SECURITY.md`, and `docs/`) from the verified archive.
4. Ensure `shelfbox` and `install.sh` remain executable.
5. Run `./install.sh` to reconcile and verify the deployment. If a remote profile is active, confirm `./shelfbox remote show` and `./shelfbox doctor` after reconciliation.

Never copy the archive's `.env` over the existing `.env`; it contains unusable defaults for an existing deployment. Never recreate or remove the data volume during a Shelfbox upgrade. Never change `HERMES_IMAGE` unless you intend a Hermes image update.

A dedicated atomic Shelfbox release-upgrade command with rollback is a separate product capability from Hermes image updates. Until that command is available, keep the previous verified release archive so you can return to it.

### Pin or roll back to a previous Shelfbox release

Release archives remain available so operators can pin a known-good Shelfbox version. To pin or return to a previous release:

1. Verify and extract that previous release archive in a temporary directory.
2. Replace only release-managed files in the existing project directory with files from that archive:
   `shelfbox`, `install.sh`, `compose*.yaml`, `.env.example`, `VERSION`, `LICENSE`, `README.md`, `CHANGELOG.md`, `SECURITY.md`, and `docs/`.
3. Do not copy the archive's `.env` over the existing `.env`. Keep `.env`, `backups/`, `.shelbox/`, and the Hermes data volume in place.
4. Ensure `shelfbox` and `install.sh` are executable, then run `./install.sh`.
5. Confirm `./shelfbox --version`, `./shelfbox status`, and `./shelfbox doctor`.

Shelfbox does not automatically replace release files or move the Hermes image pin. If reconciliation fails, restore from the verified backup and keep the previous release files available for the next attempt.

### Compatibility checks

- `SHELBOX_STATE_VERSION=1` is the current deployment state format.
- Older `.env` files without `SHELBOX_STATE_VERSION` are treated as version 1.
- Unknown `.env` keys are preserved.
- A future or unreadable state version is rejected with a clear error before mutation.
- Restoring a backup after an application migration restores the older data snapshot and discards changes made after that backup.

## Hermes image updates

Hermes Docker installs are updated on the host by pulling a digest-pinned image and recreating the container with the same data volume. `hermes update` inside the container refuses image-managed installs; use `./shelfbox update`.

### Check without changing anything

```bash
./shelfbox update --check
./shelfbox update --check --ref "nousresearch/hermes-agent:v1.1.2@sha256:..."
```

### Apply an explicit pin

```bash
./shelfbox update --apply "nousresearch/hermes-agent:v1.1.2@sha256:..."
```

Or resolve the newest stable official release tag:

```bash
./shelfbox update --latest
```

The update flow checks image identity and architecture, pulls before stopping, takes a full pre-update data backup, rewrites `HERMES_IMAGE` only after apply, recreates and verifies the service, and attempts rollback to the previous image and data on failure. Existing installations are never moved to a new default pin unless the operator runs an update.

### Startup migrations and rollback risk

Hermes performs configuration-schema migrations against `/opt/data/config.yaml` on startup and writes timestamped backups next to `config.yaml` and `.env`. Rolling back after a successful migration restores the old image and the pre-update volume snapshot, discarding data changes made after the upgrade. If rollback fails, keep the recovery artifacts and root cause output; do not delete backups.

Do not run a second gateway against the volume during an update. Do not manually edit `HERMES_IMAGE` in `.env` while the service is running as a shortcut; use the update command so backups and rollback remain part of the workflow.

## Default pin policy

A Shelfbox release may update the default Hermes pin in `.env.example` and `compose.yaml` only after both supported architectures pass compatibility, install, upgrade, migration, and rollback checks. That default affects new installations only. Existing installations remain on their pinned image until explicitly updated.

## Hotfix policy

Broken releases are never silently deleted. A broken release is superseded by a patch release with an explanatory changelog entry. Operators can return to the previous verified Shelfbox release archive and to the previous Hermes image pin and backup. Security fixes use the private reporting process in `SECURITY.md`.
