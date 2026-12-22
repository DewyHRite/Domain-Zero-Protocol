<!-- [CORE FILE] - Domain Zero Protocol v9.13.0 -->
# Upgrade an existing installation to Domain Zero Protocol v9.13.0

Use this guide for an existing Domain Zero Protocol project. If your project is still on v8.x, start with the [8.x to 9.x state migration](../installation/IMPLEMENTATION_GUIDE.md#8x--9x-state-migration).

## Before upgrading

1. From the project root, run `scripts/brain.ps1 status` on Windows or `bash scripts/brain.sh status` on macOS or Linux. Record the reported Cortex data directory. If several projects intentionally share an install group, identify the other projects before changing that configuration.
2. Stop Cortex UI and wait for any indexing or backup jobs to finish. Keep a timestamped backup of the project configuration, project state, protected records, and the Cortex store. Also back up every release-owned part the upgrade replaces, as listed in Step 1 of the [in-place upgrade flow](../installation/IMPLEMENTATION_GUIDE.md#in-place-upgrade-flow-existing-projects): `protocol/`, `scripts/`, `dzp.py`, `cortex_ui/`, the requirements files, and the slash commands. Keep encrypted backups encrypted and preserve access to their existing key material.
3. When the v9.13.0 assets are available, obtain the payload and its matching manifest from the official Domain Zero Protocol release. Use a trusted copy of the verifier to verify and extract them into a new staging directory in one step.

   ```text
   python scripts/verify-payload.py dzp-payload-v9.13.0.zip --manifest dzp-payload-v9.13.0.manifest.json --extract-to staged-v9.13.0
   ```

## Apply the update in place

Follow the [in-place upgrade flow](../installation/IMPLEMENTATION_GUIDE.md#in-place-upgrade-flow-existing-projects). Update the release-owned files and merge new configuration defaults into your existing settings. Keep your project state, protected records, session history, custom configuration, and existing Cortex store in place. The release payload includes the built Cortex UI assets. Copy the Cortex UI backend and its bundled assets together.

Install the UI dependencies in the same Python environment that runs Domain Zero Protocol.

```text
python -m pip install -r requirements-cortex-ui.txt
```

If you launch Cortex from a Git worktree or a moved project directory, check the resolved store before using the UI. The default install identity is derived from the repository path. A different path can select a different store. When projects intentionally share a store, use their established install group and follow the [Cortex data-location guidance](DZP_CORTEX.md#7-data-location--safety).

## Upgrade an existing Cortex database

The application leaves an existing database at its current schema until you upgrade it. Saved investigations and Forget require newer tables. New installations already have the current schema.

1. Shut down Cortex UI and wait for indexing, backups and other Cortex jobs to finish. Update every Domain Zero Protocol installation that uses the same store and run its Cortex status command so it registers its current engine version. Use the same OS account, project root, Python environment and Cortex configuration you use for that store. An encrypted store must have its existing key available to that account.
2. Check which database will be upgraded. Run `scripts/brain.ps1 upgrade-schema` on Windows or `bash scripts/brain.sh upgrade-schema` on macOS or Linux. Confirm that the reported path is your intended store.
3. Run the same command with `--i-have-upgraded-all-installs` to apply the upgrade. The command takes and reports a verified snapshot before changing the schema, preserves the store's encryption, and upgrades the schema in a single transaction. Keep the reported backup and its manifest until you have verified the upgrade.
4. Restart Cortex UI. Open Research Studio, select **Saved investigations** and confirm the screen loads.

If the command identifies another installation with older schema support, update it and run that installation's status command before retrying. The command has no option to skip or ignore a registered installation. A project you deleted keeps its registration in the store, so it still blocks the upgrade, and neither step below can run until you have a checkout of it again. Two ways to clear it: bring that installation to the current engine and run its status command (use a checkout that resolves to the same install identity, meaning the same project path or the same install group), or run `brain reset --scope self --yes` from that installation, which removes its registration and also deletes that installation's own indexed data from the shared store. Take a backup first and coordinate with every project that shares the store. If the database upgrade fails after a backup was taken, it prints the backup path and rolls back the schema changes. See [roll back](#roll-back) if you need to return to the prior engine.

## Verify the upgraded installation

1. Confirm your project records and local configuration are intact. Run the Cortex status command again and compare the reported data directory with the pre-upgrade value.
2. Run `python dzp.py cortex-ui --print-launcher-dir`. The command prints a `launcher` subdirectory. Compare its parent with the intended data directory from the Cortex status command. Preserve intentional UI-specific settings when comparing the paths.
3. Run `python dzp.py cortex-ui` from that project. Sign in or complete first-time enrollment for the intended store. Confirm the UI opens and the expected Cortex content is available.

If the launcher points at an unexpected store or presents a new enrollment screen for a previously enrolled installation, pause before enrolling. Compare the project root, the active install group, and the local Cortex configuration with your backup. See [Cortex data location and safety](DZP_CORTEX.md#7-data-location--safety) for configuration and recovery guidance.

## Known limits of this release

The full statement is in `CHANGELOG.md` under "Release verification and disclosed carries". In short:

- The Cortex UI is verified in Chromium and Firefox on Windows and in WebKit on Ubuntu under WSL. There is no hosted CI run, and the WebKit Seal animation check cannot attest a real hardware GPU, so GPU-accelerated rendering cost is unmeasured.
- Copy feedback in the UI is not verified with a real screen reader (NVDA, VoiceOver).
- The CLI and API parity suite does not run every case: 126 pending-route cases are skipped on every platform by the owner's disposition for this release only.
- `/dzp-train` works only in the maintainer repository. On a consumer install it refuses, because the approval record it checks is not in the shipped issue registry; this release labels it that way and does not change that.
- The `.gitignore` template that ships with v9.13.0 ignores the write-attestation key, ledger and lock (`.protocol-state/.attestation.*`), the `/session transfer` handoff files and `.protocol-state/brain/brain.config.local.yaml`. The v9.12.1 template did not. An existing install keeps its own `.gitignore`; if yours lacks those lines, add them before running `git add -A`.
- `requirements-cortex-ui.txt` now installs `argon2-cffi` and `tzdata`, which first-time owner enrollment needs (without `tzdata`, every time zone is refused on Windows). The install command above covers both.
- Cortex and the Cortex UI are documented for Python 3.9 to 3.12. The pinned `fastembed` 0.3.6 requires Python below 3.13, so the Cortex install does not work on Python 3.13 or later (`ISS-FASTEMBEDPY313-9.13.0-P3-001`, an owner-accepted carry to v9.13.x; the same pin shipped in v9.12.1). The Python range of the protocol tooling that does not need `fastembed` is not narrowed.
- On Windows without `requirements-enc.txt` installed, the terminal owner-password reset is refused with a misleading message (`ISS-RESETNOPYWIN32-9.13.0-P2-001`, an owner-accepted carry to v9.13.x). Install `requirements-enc.txt` first. That file pins `pycparser` 3.0 and cannot be installed on Python 3.9 (`ISS-ENCPYCPARSER39-9.13.0-P3-001`).
- Issues that are not yet closed are listed in the changelog's Known Issues section and are carried to v9.13.x.

## Roll back

Stop the updated UI before restoring anything. Restore every part you backed up before the upgrade, not only the protocol files and configuration: `protocol/`, `scripts/`, `dzp.py`, `.protocol-state/` (this holds the Cortex engine), `cortex_ui/` with its bundled assets, the requirements files, the slash commands, and `protocol.config.yaml`. Restoring only some of them leaves a mix of both releases. Then reinstall the requirements from the restored files. If the Cortex store also needs recovery, follow the [Cortex backup and migration guidance](DZP_CORTEX.md#4-migrations-v1--v4) and use a backup compatible with the prior engine. If other projects share the store, coordinate recovery with those projects before restoring it.
