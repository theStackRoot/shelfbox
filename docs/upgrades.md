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

The supported install input is a verified release archive from GitHub Releases. `./shelfbox update` is not a Shelfbox upgrade command. The separate release command is:

```bash
./shelfbox release upgrade <verified-release-archive.tar.gz>
# Alias: ./shelfbox upgrade <verified-release-archive.tar.gz>
```

The archive must have its `.sha256` sidecar or be listed in a sibling `SHA256SUMS` file. Shelfbox copies the archive into a private staging directory, verifies the checksum, validates every archive member and `RELEASE.json` field/type/file hash, and rejects unexpected paths such as `.env`. Before modifying the deployment it takes the mutation lock, checks that release-managed files have not been locally modified (using `.shelfbox-release.json` or `RELEASE.json` file hashes), snapshots managed files and private state, replaces managed code atomically, and runs reconciliation with the effective profile.

The release upgrade preserves `.env`, `backups/`, generated `.shelbox/` remote state, user-added files, and the Hermes data volume. It never changes the existing `HERMES_IMAGE` pin. On failure it restores the previous managed files and configuration, restarts and verifies the previous stack, and reports the result truthfully. If rollback is incomplete, keep the reported pre-change archive and the private `.shelbox/transactions/` recovery directory.

Before upgrading Shelfbox, read `CHANGELOG.md` and release notes, verify the archive checksum and provenance when available, and take a Hermes data backup with `./shelfbox backup`. Keep the previous verified release archive so you can return to it.

### Pin or roll back to a previous Shelfbox release

Release archives remain available so operators can pin a known-good Shelfbox version. To pin or return to a previous release, download and verify that archive, then run the same command with the previous archive:

```bash
./shelfbox release upgrade <previous-verified-release-archive.tar.gz>
```

The command preserves `.env`, `backups/`, `.shelbox/`, generated remote state, and the Hermes data volume, and does not change `HERMES_IMAGE`. Confirm `./shelfbox --version`, `./shelfbox status --json`, and `./shelfbox doctor --json` afterwards. If the archive upgrade fails, restore from the reported recovery path or verified backup and keep the previous release archive available. A manual managed-file replacement remains possible as a disaster-recovery fallback; never copy the archive's `.env` over the existing `.env`.

### Compatibility checks

- `SHELBOX_STATE_VERSION=1` is the current deployment state format.
- Older `.env` files without `SHELBOX_STATE_VERSION` are treated as version 1.
- Unknown `.env` keys are preserved.
- A future or unreadable state version is rejected with a clear error before mutation.
- Restoring a backup after an application migration restores the older data snapshot and discards changes made after that backup.

## Hermes image updates

Hermes Docker installs are updated on the host by pulling a digest-pinned image and recreating the container with the same data volume. `hermes update` inside the container refuses image-managed installs with exit code `2`; use `./shelfbox update`.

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

The update flow checks the official repository, tag and digest pin, platform manifest and host architecture, probes the target image for required public Hermes commands and config support, pulls before stopping, takes a full pre-update data backup, rewrites `HERMES_IMAGE` only after apply, recreates and verifies the service, and attempts transactional rollback to the previous image and data on failure. A platform mismatch or unreadable platform manifest is a hard refusal before the running service is stopped. Existing installations are never moved to a new default pin unless the operator runs an update.

The transaction snapshot captures host `.env`, generated remote files, Hermes configuration/secrets, Webapp registration state, and previous service state. A successful rollback restarts and verifies the previous stack; if rollback is incomplete, Shelfbox retains the pre-update archive and private `.shelbox/transactions/` recovery directory, prints their paths, and reports which checks failed.

### Startup migrations and rollback risk

Hermes performs configuration-schema migrations against `/opt/data/config.yaml` on startup and writes timestamped backups next to `config.yaml` and `.env`. Rolling back after a successful migration restores the old image and the pre-update volume snapshot, discarding data changes made after the upgrade. If rollback fails, keep the recovery artifacts and root cause output; do not delete backups.

Do not run a second gateway against the volume during an update. Do not manually edit `HERMES_IMAGE` in `.env` while the service is running as a shortcut; use the update command so backups and rollback remain part of the workflow.

If automatic rollback is incomplete, keep the pre-update archive and private recovery directory named in the error, do not start another gateway, and follow the recovery steps in [backup-and-recovery.md](backup-and-recovery.md). Manual recovery uses the previous digest-pinned image and the verified pre-update archive; restoring it discards changes made after the upgrade.

## Default pin policy

A Shelfbox release may update the default Hermes pin in `.env.example` and `compose.yaml` only after both supported architectures pass compatibility, install, upgrade, migration, and rollback checks. That default affects new installations only. Existing installations remain on their pinned image until explicitly updated.

## Hotfix policy

Broken releases are never silently deleted. A broken release is superseded by a patch release with an explanatory changelog entry. Operators can return to the previous verified Shelfbox release archive and to the previous Hermes image pin and backup. Security fixes use the private reporting process in `SECURITY.md`.
