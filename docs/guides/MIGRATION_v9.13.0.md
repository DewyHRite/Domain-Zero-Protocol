<!-- [CORE FILE] - Domain Zero Protocol v9.13.1 -->
# Upgrade an existing installation to Domain Zero Protocol v9.13

Use this guide for an existing Domain Zero Protocol project. It covers v9.13.0 and v9.13.1; use the newest release. If your project is still on v8.x, start with the [8.x to 9.x state migration](../installation/IMPLEMENTATION_GUIDE.md#8x--9x-state-migration).

## Before upgrading

Install v9.13.1 or later. v9.13.0 has the older versions of two tools used below: its time migration does not fill in a
missing session setting, and its `upgrade-schema` does not ask about install groups.

1. From the project root, run `scripts/brain.ps1 status` on Windows or `bash scripts/brain.sh status` on macOS or Linux. Record the reported Cortex data directory. If several projects intentionally share an install group, identify the other projects before changing that configuration.
2. Stop Cortex UI and wait for any indexing or backup jobs to finish. Keep a timestamped backup of the project configuration, project state, protected records, and the Cortex store. Also back up every release-owned part the upgrade replaces, as listed in Step 1 of the [in-place upgrade flow](../installation/IMPLEMENTATION_GUIDE.md#in-place-upgrade-flow-existing-projects): `protocol/`, `scripts/`, `dzp.py`, `cortex_ui/`, the requirements files, and the slash commands. Keep encrypted backups encrypted and preserve access to their existing key material.
3. Download and verify the release with the block under [Obtaining a Release](../installation/IMPLEMENTATION_GUIDE.md#obtaining-a-release-verified-payload--recommended-v9102). Set `VERSION` to the release you are installing. Run the whole block again on each attempt: it extracts into a new folder every time, so files from an earlier attempt never mix in.

## Apply the update in place

Follow the [in-place upgrade flow](../installation/IMPLEMENTATION_GUIDE.md#in-place-upgrade-flow-existing-projects). Update the release-owned files and merge new configuration defaults into your existing settings. Keep your project state, protected records, session history, custom configuration, and existing Cortex store in place. The release payload includes the built Cortex UI assets. Copy the Cortex UI backend and its bundled assets together.

Install the UI dependencies in the same Python environment that runs Domain Zero Protocol.

```text
python -m pip install -r requirements-cortex-ui.txt
```

If you launch Cortex from a Git worktree or a moved project directory, check the resolved store before using the UI. The default install identity is derived from the repository path. A different path can select a different store. When projects intentionally share a store, use their established install group and follow the [Cortex data-location guidance](DZP_CORTEX.md#7-data-location--safety).

The Cortex UI now signs you out after 2 hours without activity instead of 30 minutes, and you can sign back in on the same page for 12 hours instead of 15 minutes. If other people use the computer, set the earlier limits under `cortex_ui` in `protocol.config.yaml`: `session_idle_timeout_seconds: 1800`, `session_reauth_window_seconds: 900` and `session_warning_seconds: 300`.

If Git keeps your `.dzp-domain/domain.record.md`, the commit check now also looks for secrets in it. After you update `scripts/`, run `python scripts/scan_protected_records.py .dzp-domain/domain.record.md`. If it finds a real password or key, change that credential first. Then replace each value it names with `[PASSWORD]`, and commit the record once with `DZP_ALLOW_PROTECTED_REWRITE=1`. That override turns off the append-only check for that commit. It is meant for emergency restores, so use it here only if the project owner approves it as a one-time exception. There is no other way to pass the check while the value is in the record. The old value also stays in your Git history, which is why you change the credential first.

## Projects with their own CLAUDE.md

From v9.11.0, `protocol/CLAUDE.md` is a short pointer to the `CLAUDE.md` at the project root, which is expected to hold the protocol text. If your root `CLAUDE.md` holds your project's own instructions instead, keep it, and do these steps:

1. Copy the `CLAUDE.md` from the verified release to `protocol/DZP-PROTOCOL-REFERENCE.md`, so the full protocol text stays in the project. Name that file in your root `CLAUDE.md`, so agents know where to look. If that file is already there from an earlier upgrade, compare it with your previous release first. If you changed it, save your version under an unused name before you replace it.
2. Copy the eight marked safety blocks from the release's `CLAUDE.md` into your own `CLAUDE.md`. If yours already has a block with the same name, replace that block where it is. Add only missing blocks, at the end of the file. Each name must appear once. Each block starts with a line such as `<!-- AGENTS-SYNC:legal-notice:begin -->` and ends with the matching `:end` line. Include both marker lines and change nothing between them. The names are `legal-notice`, `kill-switch`, `safety-hierarchy`, `rule1-core`, `rule2`, `rule5`, `rule8-core` and `rule9-full`.
3. Use the release's `AGENTS.md`, merged with any instructions of your own.
4. Run `python scripts/check_agents_md_sync.py`. It must pass before you can commit either file. At each upgrade, repeat these steps and replace the existing blocks with the ones from the new release.

## Convert older timestamps

Do this if you are upgrading from a version before v9.12.0, or if commits are refused because `late_night_end_hour` is missing. Older versions saved some times without a time zone. This step converts the ones it can identify and marks the project state as migrated. It also adds the session setting `late_night_end_hour` to the project state and the legacy session file, where that file has a thresholds section without it. It reports a session file it can't read and leaves it alone.

1. Back up `.protocol-state/project-state.json`, and the legacy `.protocol-state/session-state.json` if the project has one. The script updates both.
2. Run the check. It changes neither file and writes a report under `.protocol-state/migrations/`.

   ```text
   python .protocol-state/migrate_time_schema_9_12.py --dry-run
   ```

3. Read the counts it prints. Times it can't identify are listed as ambiguous and are left as they are, unless you decide each one in a decision file. Only the apply step reads that file, so the check does not tell you whether it fits. The format is described in the script's `_load_adjudication` function.
4. Apply it. If you wrote a decision file, add `--adjudication <file>`.

   ```text
   python .protocol-state/migrate_time_schema_9_12.py --execute
   ```

   It asks you to type `execute` before it changes anything.

5. Run `python scripts/validate-protocol.py --check`.

If the project state changes between the check and the apply step, the script refuses to continue. Starting or updating a session changes it. Before the check, make sure no session command is still running, and don't start one until step 5 has passed. The script and the session commands write the same files. If it refuses, run the check again and go through your decision file before you use it again. A decision names a time by its position in a list, so after the state has changed it can point at a different time. Compare each one with the new report, and correct any that moved. Keep the backup from step 1 until you are finished.

`--rollback` restores `project-state.json` from the newest migration backup only. It does not restore `session-state.json`. If you ran the migration more than once, the newest backup already holds migrated data, so restore both files by hand from the copies you made in step 1.

## Replace an old integrity baseline

Skip this if the project has no `.protocol-state/security/file-integrity.json`. The format of that file has changed. An old one has a `files` section with entries in it and no `hashes` section, and `verify-installation.py` refuses it with a message that calls it an older format. If the message says anything else, treat the file as damaged and find out why before you replace it.

1. Confirm that the installed files match the verified release. The new baseline trusts whatever is on disk.
2. Rename the old file, for example to `file-integrity.old.json`. Use a name that is not taken. Creating a baseline does not replace an existing one.
3. Create the new baseline, then check it.

   ```text
   python scripts/verify-installation.py --init-integrity
   python scripts/verify-installation.py --require-integrity
   ```

   `--require-integrity` fails if there is no baseline. Without it, a missing baseline still passes.

## Upgrade an existing Cortex database

The application leaves an existing database at its current schema until you upgrade it. Saved investigations and Forget require newer tables. New installations already have the current schema.

1. Shut down Cortex UI and wait for indexing, backups and other Cortex jobs to finish. Update every Domain Zero Protocol installation that uses the same store and run its Cortex status command so it registers its current engine version. Use the same OS account, project root, Python environment and Cortex configuration you use for that store. An encrypted store must have its existing key available to that account.
2. Check which database will be upgraded. Run `scripts/brain.ps1 upgrade-schema` on Windows or `bash scripts/brain.sh upgrade-schema` on macOS or Linux. Confirm that the reported path is your intended store.
3. Run the same command with `--i-have-upgraded-all-installs` to apply the upgrade. The command takes and reports a verified snapshot before changing the schema, preserves the store's encryption, and upgrades the schema in a single transaction. Keep the reported backup and its manifest until you have verified the upgrade.

   If the store uses an install group, the command also needs `--confirm-install-group <name>`. The projects in a group share one registration, so the command can't detect an older one. Check every project in the group yourself first. The check in step 2 prints your project's own group. The apply command may refuse and name more groups that use the store. Check those projects too, then give every name, separated by commas.
4. Restart Cortex UI. Open Research Studio, select **Saved investigations** and confirm the screen loads.

If the command identifies another installation with older schema support, update it and run that installation's status command before retrying. The command has no option to skip or ignore a registered installation. A project you deleted keeps its registration in the store, so it still blocks the upgrade, and neither step below can run until you have a checkout of it again. Two ways to clear it: bring that installation to the current engine and run its status command (use a checkout that resolves to the same install identity, meaning the same project path or the same install group), or run `brain reset --scope self --yes` from that installation, which removes its registration and also deletes that installation's own indexed data from the shared store. Take a backup first and coordinate with every project that shares the store. If the database upgrade fails after a backup was taken, it prints the backup path and rolls back the schema changes. See [roll back](#roll-back) if you need to return to the prior engine.

## Verify the upgraded installation

1. Confirm your project records and local configuration are intact. Run the Cortex status command again and compare the reported data directory with the pre-upgrade value.
2. Run `python dzp.py cortex-ui --print-launcher-dir`. The command prints a `launcher` subdirectory. Compare its parent with the intended data directory from the Cortex status command. Preserve intentional UI-specific settings when comparing the paths.
3. Run `python dzp.py cortex-ui` from that project. Sign in or complete first-time enrollment for the intended store. Confirm the UI opens and the expected Cortex content is available.

If the launcher points at an unexpected store or presents a new enrollment screen for a previously enrolled installation, pause before enrolling. Compare the project root, the active install group, and the local Cortex configuration with your backup. See [Cortex data location and safety](DZP_CORTEX.md#7-data-location--safety) for configuration and recovery guidance.

## Known limits of this release

The full statement is in the v9.13.0 part of `CHANGELOG.md` under "Release verification and disclosed carries". In short:

- The Cortex UI is verified in Chromium and Firefox on Windows and in WebKit on Ubuntu under WSL. There is no hosted CI run, and the WebKit Seal animation check cannot attest a real hardware GPU, so GPU-accelerated rendering cost is unmeasured.
- Copy feedback in the UI is not verified with a real screen reader (NVDA, VoiceOver).
- The CLI and API parity suite does not run every case: 126 pending-route cases are skipped on every platform by the owner's disposition for this release only.
- `/dzp-train` in v9.13.0 works only in the maintainer repository and refuses on a consumer install. From v9.13.1 it also works on a consumer install: the project's own approval history decides first, and the approval shipped with the release decides when the project has no registry or no record for it. An invalid or unreadable registry blocks the train.
- The `.gitignore` template that ships with v9.13.0 ignores the write-attestation key, ledger and lock (`.protocol-state/.attestation.*`), the `/session transfer` handoff files and `.protocol-state/brain/brain.config.local.yaml`. The v9.12.1 template did not. An existing install keeps its own `.gitignore`; if yours lacks those lines, add them before running `git add -A`.
- `requirements-cortex-ui.txt` now installs `argon2-cffi` and `tzdata`, which first-time owner enrollment needs (without `tzdata`, every time zone is refused on Windows). The install command above covers both.
- Cortex and the Cortex UI are documented for Python 3.9 to 3.12. The pinned `fastembed` 0.3.6 requires Python below 3.13, so the Cortex install does not work on Python 3.13 or later (`ISS-FASTEMBEDPY313-9.13.0-P3-001`, an owner-accepted carry to v9.13.x; the same pin shipped in v9.12.1). The Python range of the protocol tooling that does not need `fastembed` is not narrowed.
- On Windows without `requirements-enc.txt` installed, the terminal owner-password reset is refused with a misleading message (`ISS-RESETNOPYWIN32-9.13.0-P2-001`, an owner-accepted carry to v9.13.x). Install `requirements-enc.txt` first. That file pins `pycparser` 3.0 and cannot be installed on Python 3.9 (`ISS-ENCPYCPARSER39-9.13.0-P3-001`).
- Issues that are not yet closed are listed in the changelog's Known Issues section and are carried to v9.13.x.

## Roll back

Never restore the whole `.protocol-state/` folder: that would overwrite records written since the upgrade.

1. Stop the updated UI. Run the backup block in Step 1 of the [in-place upgrade flow](../installation/IMPLEMENTATION_GUIDE.md#in-place-upgrade-flow-existing-projects) again. It saves the current state in a new folder.
2. From the backup made **before** the upgrade, restore `protocol/`, `scripts/`, `dzp.py`, `cortex_ui/` with its bundled assets, the requirements files, the slash commands and `protocol.config.yaml`. Restore all of them, because a mix of both releases does not work. If you changed `protocol.config.yaml` after the upgrade, compare it with the copy step 1 saved and put your own changes back. Also restore the root `CLAUDE.md` and `AGENTS.md`. If one of them holds your own instructions, undo only what the upgrade changed in it, such as the reference to `protocol/DZP-PROTOCOL-REFERENCE.md` and the marked safety blocks, and keep your later edits.
3. Run the block in Step 2 of the in-place upgrade flow. Leave `RELEASE` as the release you are leaving, and set `FROM` to the full path of the backup from before the upgrade. It restores the older tools in `.protocol-state/` and leaves your records, issue registry, archives, session data and project state alone.
4. Keep the current `project-state.json` and set its protocol version back. If the older release can't read it, compare it with the one in the backup and merge the two. Don't replace it.
5. Reinstall the requirements from the restored files, [install the git hooks](../installation/IMPLEMENTATION_GUIDE.md#post-upgrade--post-clone-install-or-re-install-the-git-hooks) again, run `python scripts/validate-protocol.py --check`, and [commit](../installation/IMPLEMENTATION_GUIDE.md#commit-an-installation-or-upgrade).

If the Cortex store also needs recovery, follow the [Cortex backup and migration guidance](DZP_CORTEX.md#4-migrations-v1--v4) and use a backup compatible with the prior engine. If other projects share the store, coordinate recovery with those projects before restoring it.
