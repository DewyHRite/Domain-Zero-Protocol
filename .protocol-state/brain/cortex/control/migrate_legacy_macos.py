"""Legacy macOS Cortex data migration (v9.13.0 UI-11, Phase 2 -- governing spec
`docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
§18.2, 2026-08-09 engineering plan UI-11 row).

Governing §18.2: "Existing macOS data under the legacy
`~/.local/share/dzp-cortex` default is discovered and migrated through a
dry-run, backup, conflict detection, atomic cutover, and rollback flow. The
launcher must not silently create a second empty Cortex when legacy data
exists." This module is the ONLY implementation of that flow.

MACOS-ONLY, LIVES IN PHASE 2 BY DESIGN: this is macOS-only functionality --
Windows and Linux installs have never had a `~/.local/share/dzp-cortex`
"legacy" default distinct from their platform-directory-resolved location, so
there is nothing to migrate on those platforms. It lives in this phase (not
gated behind Phase 7's cross-platform packaging) because it is a prerequisite
for any macOS control-store bootstrap (UI-05's `control.db` must resolve to
the SAME directory a pre-migration macOS install's Cortex data already lives
under, or a fresh, empty `control.db` would silently appear beside a
populated legacy `brain.db`). On every OTHER platform this module is a
documented no-op: every public entry point below returns a typed result with
`platform_applicable=False` and touches no filesystem path -- it never raises
for the "wrong platform" case.

PATH DERIVATION (task brief: "REUSE [paths.py] for both legacy and target
path derivation; do not hand-roll platform detection beyond what §18.2
requires"): `legacy_root_for()` reconstructs governing §18.2's literal legacy
default (`~/.local/share/dzp-cortex/<segment>`) using
`paths.resolve_install_segment()` for the per-install segment -- the SAME
segment `paths.data_dir()` itself uses -- rather than inventing a second
identity scheme. `target_root_for()` is `paths.data_dir()` UNCHANGED. No new
platform-detection logic is added anywhere in this module beyond the single
`is_macos()` predicate governing §18.2 itself requires ("macOS-only
functionality").

TESTABILITY (task brief): every function that actually touches the
filesystem (`detect`, `dry_run`, `execute_cutover`, `execute_rollback`) takes
already-resolved `Path` parameters and is fully platform-agnostic --
exercised directly against `tmp_path` fixtures standing in for the legacy and
target roots, on any host OS, with zero macOS-specific code active. Only the
thin `run_*` wrappers touch real paths (via `legacy_root_for()`/
`target_root_for()`) and the platform gate; the gate itself takes an
INJECTABLE `platform_name` parameter (default `sys.platform`) rather than
reading `sys.platform` internally at every call site, so the "non-macOS
no-op" behaviour is exercised on Windows CI without monkeypatching `sys`.

COMPUTE/RENDER RULING: every function in this module returns a typed
dataclass result. Nothing here calls `print`/`sys.exit`/`input`, and no
function raises for an EXPECTED failure mode (wrong platform, no legacy
data, conflicting data at both locations, an unreadable/corrupt legacy tree,
a failed backup, a failed move, a failed verification, or a failed
rollback) -- each of those is a typed `ok=False` (or
`platform_applicable=False`) result, never an exception a caller must catch.
`LegacyMigrationVerificationError` (`cortex/errors.py`) is used internally as
a same-call control-flow signal only; it never crosses a public function's
boundary (see that class's own docstring).

ATOMICITY (task brief: "document the choice"): the final swap of legacy data
into the target location always happens via a SINGLE `os.rename`/
`os.replace` call onto a path that does not yet exist -- `_atomic_directory_move()`
first tries a direct `os.rename(legacy_root, target_root)` (atomic and free
when both roots share a filesystem, the common case: the legacy and
platform-directory-resolved roots are both under the same-user home-adjacent
data tree). If that raises `OSError` (cross-device / cross-volume -- not
reachable on a single-volume macOS install, but the fallback exists so this
module never assumes single-volume), it falls back to a staged
copy-verify-swap: copy the legacy tree into a hidden temporary sibling of
`target_root` (guaranteed same filesystem as the swap target), verify the
staged copy's manifest matches the source's byte-for-byte (relative path ->
size) BEFORE touching `target_root` at all, then perform the actual swap as
the ONE `os.replace()` call. Either strategy means `target_root` is either
fully absent or fully populated at every observable instant -- there is no
window where a reader could see a partially-written target. Any failure
before that single swap call leaves `target_root` completely untouched;
the destructive step this module cannot make unconditionally atomic is the
PRIOR one (backing the old, empty-or-absent `target_root` out of the way so
the swap's destination is clear) -- that step, and the mandatory backup it
performs, is why `execute_cutover()` follows the same
backup-before-mutate/verify-before-copy/verify-after-copy discipline
`cortex/recover.py`'s UI-01g functions established for `brain reset`/
`brain restore`, and why `execute_rollback()` exists as a first-class,
independently callable recovery path for the (deliberately exercised in
tests, not merely theorized) case where a post-swap verification fails.

KEYRING INVARIANT (absolute, per task brief): this module NEVER touches the
OS keyring, `cortex/crypto.py`'s pepper/key material, or any credential
store. It moves FILES ONLY -- a `brain.db.salt` sidecar or an encrypted
`brain.db` travels with the rest of the legacy tree exactly like any other
file, but the KEY that decrypts it (if one exists, in the OS keyring or an
env var) is never read, written, or referenced anywhere in this module. A
migrated encrypted Cortex remains exactly as encrypted, and exactly as
unlockable with the SAME existing key material, after cutover as before it.

RISK REGISTER ITEM 3: this module never imports `store.py` (the `brain.db`
engine), never opens a `brain.db`/`control.db` connection, and has no
dependency on the vector/embedding stack -- it treats every file under the
legacy/target roots (including `brain.db` itself) as an opaque filesystem
object to be moved, never as a database to be opened or inspected.

FINDING 1 REMEDIATION (Megumi T2 checkpoint UI-08/UI-11, 2026-08-11;
SEC-CORTEXUI-9.13.0-004, P2): `_atomic_directory_move()`'s final swap (both
the `os.rename` fast path and the `copy-verify-swap` fallback's final
`os.replace`) lands `target_root` with the LEGACY tree's own original
permission bits -- `recovery.ensure_owner_only_dir()` only hardens AT
CREATION time (its own documented "EXISTING-PATH GAP"), so calling it on the
now-existing, freshly-populated `target_root` would only warn, never
chmod/re-ACL it. `execute_cutover()` now runs a dedicated post-move
owner-only hardening pass over `target_root` (`_harden_target_root_post_move`,
below) after a successful move+verify, using the SAME platform primitives
`ensure_owner_only_dir()`/`repair.py`'s `_harden_existing()` already use for
a directory (POSIX `os.chmod(0o700)`; Windows
`crypto._harden_windows_acl(path, is_dir=True)`, fail-soft by that
primitive's own design). Governing §18.2's "existing unsafe modes produce an
explicit repair decision and audit event" is satisfied two ways: the typed
`TargetHardeningDecision` record is ALWAYS surfaced on `CutoverResult`
(`hardening_applied`/`repair_decision` -- honest even with no listener), and
an optional, injectable `audit_emitter` callable (default `None`, a no-op) is
invoked with that same record whenever hardening was actually needed. This
module still never imports `cortex.control.audit` or opens a `control.db`
connection itself (RISK REGISTER ITEM 3 stands) -- the future launcher task
that wires this migration to a live caller is expected to pass
`audit.record_event` (type `system.integrity_drift`, already in its
`TYPE_CATALOGUE`) bound to ITS OWN open `conn`, e.g.
`audit_emitter=lambda d: audit.record_event(conn, type="system.integrity_drift", ...)`.

WIRED (v9.13.0 UI-17): `cortex_ui/launcher.py` is now that live caller --
its macOS bootstrap path invokes `run_cutover(audit_emitter=...)` with a
LAZY closure that opens its own `control.db` connection only at call time
(see that module's `_build_macos_migration_audit_emitter()` docstring for
why opening the connection any earlier would itself create a false
"target already has data" conflict on a first launch).

STDERR-ON-SWALLOW (v9.13.0 UI-17 carry, Megumi non-blocking observation):
`execute_cutover()`'s own `except Exception: pass` around the
`audit_emitter` call now emits a visible, non-fatal `warnings.warn()`
before continuing -- the SAME mechanism `recovery.ensure_owner_only_dir()`
uses for its own "visible, never fatal" posture (required here, never the
stdlib output builtin this module's own
`test_migrate_module_has_no_print_or_sys_exit` static contract test
forbids in this file's source) -- instead of swallowing a failing audit
sink in total silence. The migration itself is still never failed by a
failing emitter.

FINDING 2 REMEDIATION (same checkpoint; SEC-CORTEXUI-9.13.0-005, P3):
`_scan_tree()`'s `Path.is_file()` and the fallback's `shutil.copytree()`
both follow/dereference symlinks, so a symlink planted inside the legacy
tree could import external file content into the new Cortex-managed
location, to be trusted as local data. Per Megumi's preferred remediation,
`execute_cutover()`'s Stage 1 (verify-before-copy) now rejects the cutover
outright -- typed `outcome="symlink_rejected"`, nothing mutated -- if
`_find_symlinks()` finds ANY symlink anywhere under the legacy tree, on
either the rename or copy-verify-swap strategy (the check runs before either
is attempted). `dry_run()` surfaces the same condition
(`contains_symlinks`/`symlinked_files`) without mutating anything, matching
its existing read-only contract.

SEC-CORTEXUI-9.13.0-006 REMEDIATION (Megumi re-review finding N1, 2026-08-11,
P2, CWE-59/CWE-367): `_harden_target_root_post_move()`'s original
implementation performed `_recovery.verify_owner_only(target_root)` and then
(POSIX) `os.chmod(str(target_root), 0o700)` as two SEPARATE, independently
pathname-resolved operations -- the exact verify-then-chmod TOCTOU/
symlink-swap pattern `cortex/repair.py`'s own `_harden_existing()`/
`apply_repairs()` already found and fixed elsewhere in this codebase
(SEC-001, 2026-08-06 Toji audit, CWE-59/CWE-367). This function now mirrors
that established fix's CALLING CONVENTION directly (still without importing
`repair.py` itself -- only the TOCTOU-safe pattern is reused, not the
whole-inventory repair tool; see the "Deliberately LOCAL" paragraph above,
which this remediation leaves unchanged in its reasoning):

POSIX (`_harden_target_root_post_move_posix()`): validation, mutation, and
re-verification are bound to ONE `os.O_NOFOLLOW | os.O_DIRECTORY`-opened
descriptor (`os.fstat`/`os.fchmod`), with an `st_dev`/`st_ino` identity
comparison against the `os.lstat(target_root)` captured on entry to
`_harden_target_root_post_move()` -- the SAME primitive-level pattern
`repair.py::apply_repairs()`'s POSIX branch uses. `_recovery.
verify_owner_only()` (pathname-based) is deliberately NOT called on this
lane any more; the owner-only check itself is now computed from the SAME
bound descriptor (`stat.S_IMODE(fstat.st_mode) & 0o077 == 0`), matching
`repair.py`'s own POSIX branch, which made the identical substitution for
the identical reason.

Windows (`_harden_target_root_post_move_windows()`): `crypto.
_harden_windows_acl` remains pathname-based -- no fd/handle-based hardening
primitive is available in this codebase's dependency set without a hard
`pywin32` requirement (see `repair.py`'s own SEC-001 WINDOWS RESIDUAL note,
reused verbatim here rather than inventing new Windows machinery, per this
finding's own recommendation). The SAME narrowing measure
`repair.py::apply_repairs()`'s Windows branch applies is mirrored: an
immediate pre-harden re-`lstat()` identity check (against the entry-point
lstat) before calling `_harden_windows_acl`, and a post-harden re-`lstat()`
identity check immediately after it returns. A node swapped in during
either sub-window is DETECTED (never silently certified as hardened) -- it
is still not, and cannot be, fully PREVENTED on this platform without that
fd/handle primitive; an ACCEPTED RESIDUAL, matching `repair.py`'s own
documented posture for this exact primitive, not a new one invented for
this module.

Both lanes preserve the pre-existing contract exactly: never raises (every
failure mode -- a detected swap, an OSError opening/(l)stat-ing the path, a
chmod/ACL failure -- is caught and reflected via `hardening_verified=False`
in the returned decision, never propagated), and always returns a
`TargetHardeningDecision` unconditionally.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import warnings
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .. import install_lock as _install_lock
from .. import install_marker as _install_marker
from .. import paths as _paths
from .. import recovery as _recovery
from ..errors import LegacyMigrationVerificationError

MACOS_PLATFORM_NAME = "darwin"

# Governing §18.2's literal legacy macOS default, reconstructed relative to
# the user's home directory: ~/.local/share/dzp-cortex/<segment>.
_LEGACY_BASE_SEGMENTS = (".local", "share", "dzp-cortex")

_NOT_MACOS_REASON = (
    "legacy macOS data migration is a documented no-op on platform {platform!r} "
    "(macOS-only functionality, governing spec §18.2)"
)

# SEC-CORTEXUI-9.13.0-006: Windows reparse-point flag, referenced by
# `_harden_target_root_post_move_windows()`'s identity checks below. Plain
# integer constant defined in every CPython build regardless of host OS (it
# is not itself an OS call) -- mirrors `repair.py`'s own module-level
# constant of the same name/purpose. Only the `st_file_attributes`
# attribute it is compared against is Windows-only, and every read of it
# below goes through `getattr(..., 0)`, never an unguarded access.
_FILE_ATTRIBUTE_REPARSE_POINT = stat.FILE_ATTRIBUTE_REPARSE_POINT


# ---------------------------------------------------------------------------
# Typed results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LegacyMigrationStatus:
    """Read-only snapshot of legacy-vs-target state. Produced by `detect()`
    (and embedded in `DryRunResult`/no-op results) -- never mutates
    anything."""

    platform_applicable: bool
    legacy_root: "Path | None"
    target_root: "Path | None"
    legacy_exists: bool
    legacy_has_data: bool
    target_exists: bool
    target_has_data: bool
    conflict: bool
    already_migrated: bool
    reason: str


@dataclass(frozen=True)
class DryRunResult:
    """Result of `dry_run()`/`run_dry_run()`. Read-only by construction --
    every field is computed from `_scan_tree()`/`_find_symlinks()` reads,
    never a write.

    `contains_symlinks`/`symlinked_files` (Finding 2, SEC-CORTEXUI-9.13.0-005):
    surfaces, without mutating anything, whether a REAL cutover of this
    legacy tree would be refused (`outcome="symlink_rejected"`) rather than
    migrated -- `would_migrate_files`/`would_migrate_count` are left
    unchanged (still the raw `_scan_tree()` view) so this is purely additive.
    """

    status: LegacyMigrationStatus
    would_migrate_files: "tuple[str, ...]"
    would_migrate_count: int
    message: str
    contains_symlinks: bool = False
    symlinked_files: "tuple[str, ...]" = ()


@dataclass(frozen=True)
class TargetHardeningDecision:
    """Typed post-move repair-decision record (Finding 1,
    SEC-CORTEXUI-9.13.0-004; governing §18.2: "existing unsafe modes produce
    an explicit repair decision and audit event"). Produced by
    `_harden_target_root_post_move()` for every "migrated" `CutoverResult`,
    surfaced on `CutoverResult.repair_decision` unconditionally (whether or
    not an `audit_emitter` is supplied), and the exact object passed to
    `audit_emitter` when one is and hardening was actually needed.
    """

    target_root: Path
    was_already_owner_only: bool
    hardening_attempted: bool
    hardening_verified: bool
    detail: str


@dataclass(frozen=True)
class CutoverResult:
    """Result of `execute_cutover()`/`run_cutover()`.

    `outcome` is one of: "not_applicable" (wrong platform), "no_legacy_data"
    (nothing to migrate), "conflict_abort" (both locations have data;
    nothing mutated), "symlink_rejected" (the legacy tree contains one or
    more symlinks -- refused before any mutation, Finding 2,
    SEC-CORTEXUI-9.13.0-005), "migrated" (success), "rolled_back" (the move
    failed verification and the pre-cutover backup was successfully
    restored), or "failed" (the move failed AND rollback either was not
    possible -- no backup existed because target_root never existed -- or
    itself failed; `error` carries detail; a failed rollback is a critical
    state requiring manual intervention, surfaced verbatim in `message`).

    `hardening_applied`/`repair_decision` (Finding 1, SEC-CORTEXUI-9.13.0-004):
    populated only for a "migrated" outcome. `hardening_applied` is True iff
    a hardening ACTION was attempted (target_root was not already
    owner-only post-move); `repair_decision` is the full typed
    `TargetHardeningDecision`, always present for "migrated" regardless of
    whether hardening was needed, so the result is honest even with no
    `audit_emitter` supplied.
    """

    ok: bool
    outcome: str
    legacy_root: "Path | None"
    target_root: "Path | None"
    backup_path: "Path | None"
    moved_files: int
    message: str
    error: "str | None" = None
    hardening_applied: bool = False
    repair_decision: "TargetHardeningDecision | None" = None


@dataclass(frozen=True)
class RollbackResult:
    """Result of `execute_rollback()`/`run_rollback()`.

    `outcome` is one of: "not_applicable" (wrong platform), "no_backup"
    (backup_path is None or does not exist -- nothing to restore),
    "restored" (success), or "failed" (the restore itself raised; `error`
    carries detail -- a critical state, the backup is left in place at
    `backup_path` for manual recovery, never deleted on failure).
    `quarantined_path` is set when a (suspect, partially-migrated) prior
    `target_root` was moved aside rather than overwritten -- preserved for
    forensics, never deleted by this function.
    """

    ok: bool
    outcome: str
    target_root: "Path | None"
    backup_path: "Path | None"
    quarantined_path: "Path | None"
    message: str
    error: "str | None" = None


# ---------------------------------------------------------------------------
# Platform gate + path derivation
# ---------------------------------------------------------------------------


def is_macos(platform_name: str) -> bool:
    """The ONLY platform-detection logic this module adds (task brief: "do
    not hand-roll platform detection beyond what §18.2 requires"). Takes an
    explicit string rather than reading `sys.platform` itself so callers
    (and tests) can inject any value."""
    return platform_name == MACOS_PLATFORM_NAME


def legacy_root_for(repo_root: "str | Path", config: "dict | None" = None) -> Path:
    """Governing §18.2's literal legacy default: `~/.local/share/dzp-cortex/<segment>`.

    Uses `paths.resolve_install_segment()` for the segment -- the SAME
    per-install segment `paths.data_dir()` itself resolves to -- but
    hardcodes the `~/.local/share` base rather than delegating to
    `paths._os_data_root()`. This is deliberate: `_os_data_root()` is
    `paths.py`'s CURRENT resolution (which, as of this module's
    introduction, has no macOS-specific branch and happens to share the
    Linux XDG default) and is free to change out from under this module in
    a future macOS-specific fix. This module's entire purpose is migrating
    AWAY from the literal legacy path governing §18.2 names, independent of
    whatever `paths.py` computes today or in the future -- so it is spelled
    out explicitly here, not derived from `_os_data_root()`.
    """
    segment = _paths.resolve_install_segment(repo_root, config)
    return Path.home().joinpath(*_LEGACY_BASE_SEGMENTS) / segment


def target_root_for(
    repo_root: "str | Path", config: "dict | None" = None, *, allow_unsafe: bool = False
) -> Path:
    """The current platform-directory-resolved Cortex data root -- reuses
    `paths.data_dir()` verbatim (task brief: "REUSE it for both legacy and
    target path derivation"). NOTE: `paths.data_dir()` has a side effect
    (owner-only directory creation if absent, via
    `recovery.ensure_owner_only_dir()`) that this module does not suppress
    -- resolving the target root on a fresh install creates it empty as a
    normal consequence of asking where it is, exactly as every other Cortex
    entry point already does.
    """
    return _paths.data_dir(repo_root, config, allow_unsafe=allow_unsafe)


# ---------------------------------------------------------------------------
# Core compute: pure, platform-agnostic, operates on already-resolved Paths
# ---------------------------------------------------------------------------


def _scan_tree(root: Path) -> "dict[str, int]":
    """relative-POSIX-path -> size-in-bytes for every regular file under
    `root`, EXCLUDING G1 install-marker artifacts at the root's top level
    (ISS-MARKERMIGRATECONFLICT-9.13.0-001, see
    `install_marker.is_marker_artifact()`'s own docstring). `{}` if `root`
    does not exist or contains no (non-marker) files. Read-only; the
    manifest this returns is used both to classify "has data" and to
    verify a copy/move completed byte-for-byte (by file count and size --
    not a full content hash, matching the cost/assurance tradeoff
    `verify_restore_candidate` already accepts elsewhere in this codebase
    for non-cryptographic integrity checks).

    ISS-MARKERMIGRATECONFLICT-9.13.0-001 (root cause): `target_root_for()`
    is `paths.data_dir()` verbatim, and `data_dir()` unconditionally writes
    a G1 install marker into every directory it resolves (including one it
    just created for this very call) as a documented side effect -- see
    that function's own docstring. Before this exclusion, a target
    directory that had NEVER held any real Cortex data still scanned as
    `target_has_data=True` the instant `run_cutover()` resolved it (the
    marker file alone was enough), which made `detect()` misreport a
    perfectly safe migration as `conflict_abort` (both a scan-target and
    a real legacy `brain.db` "have data") on every real macOS
    upgrade -- confirmed by `TestFinding1TargetRootHardening::
    test_run_cutover_forwards_audit_emitter_to_execute_cutover` and
    `TestRunWrappersOnSimulatedMacos::
    test_run_cutover_end_to_end_on_simulated_macos`, both of which call
    `run_cutover()` (never `execute_cutover()` directly) with `cfg` set to
    an explicit `data_dir` override, which is why the two were the only
    failures: any test driving `execute_cutover()` on a bare `tmp_path`
    directly never has a marker file to trip over. The marker is
    bookkeeping evidence ABOUT a Cortex install, never Cortex data itself
    (see `install_marker`'s own module docstring), so excluding it here is
    a correction to what "has data" means, not a weakening of the conflict
    check: two directories that both hold ONLY a marker still correctly
    read as `target_has_data=False`/`legacy_has_data=False`, and a
    directory holding a marker PLUS `brain.db` still correctly reads as
    `target_has_data=True`.
    """
    if not root.exists():
        return {}
    manifest: "dict[str, int]" = {}
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        # SEC-DATADIRGUARD-9.13.0-P3-004 (Megumi F10, AMD10-55 batch 2 fix):
        # the marker exclusion below is TOP-LEVEL ONLY, matching this
        # function's own docstring -- `p.parent == root` guards against a
        # marker-NAMED file at any deeper level being silently uncounted
        # (real, if oddly named, user-tree content must never be invisible
        # to this manifest).
        if p.parent == root and _install_marker.is_marker_artifact(p.name):
            continue
        manifest[p.relative_to(root).as_posix()] = p.stat().st_size
    return manifest


def _find_symlinks(root: Path) -> "tuple[str, ...]":
    """Relative-POSIX-paths of every symlink (file- or directory-targeted)
    found anywhere under `root`, sorted. `()` if `root` does not exist or
    contains none. Read-only -- `Path.is_symlink()` is `lstat`-based and
    never follows the link's own target.

    Finding 2 (SEC-CORTEXUI-9.13.0-005, P3) pre-copy validation:
    `_scan_tree()`'s `Path.is_file()` FOLLOWS symlinks (a symlinked file is
    silently folded into the ordinary file manifest as if it were a regular
    file); this is the dedicated detection step run BEFORE any copy/rename
    is attempted, so a planted symlink is rejected rather than dereferenced
    and its target's content imported as trusted Cortex data.
    """
    if not root.exists():
        return ()
    found = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_symlink()]
    return tuple(sorted(found))


def _harden_target_root_post_move(target_root: Path) -> TargetHardeningDecision:
    """Post-move owner-only hardening pass over `target_root` (Finding 1,
    SEC-CORTEXUI-9.13.0-004, P2). `_atomic_directory_move()`'s final swap
    lands `target_root` with the LEGACY tree's own original permission bits
    -- `recovery.ensure_owner_only_dir()` only hardens AT CREATION time (its
    own documented "EXISTING-PATH GAP"); calling it here, on the now-
    existing, freshly-populated `target_root`, would only warn, never
    chmod/re-ACL it. This is the missing "`ensure_owner_only_dir()`-
    equivalent... harden-in-place" pass, using the SAME platform primitives
    that primitive (and `repair.py`'s `_harden_existing()`) already use for
    a directory: POSIX `os.chmod`/`os.fchmod(0o700)`; Windows
    `crypto._harden_windows_acl(path, is_dir=True)` (fail-soft by that
    primitive's own design -- never raises).

    Deliberately LOCAL to this module rather than reusing `repair.py`
    directly: that module's `apply_repairs()` operates over a FIXED,
    whole-`data_dir` inventory (memories/, model-cache/, brain.db, ...) plus
    its own TOCTOU/symlink re-check machinery, built for a repeated,
    operator-invoked tool (`brain repair-perms`) -- reusing it here would
    mean re-scanning the entire freshly-migrated tree through a subsystem
    designed for a different use case. This targets exactly the ONE path
    Finding 1 identifies (`target_root` itself), matching the narrow
    "`ensure_owner_only_dir()` but for an EXISTING path" gap -- it does not
    recurse into `target_root`'s contents (individual file-level hardening
    for brain.db etc. is `repair.py`'s established, separate concern).

    See this function's SEC-CORTEXUI-9.13.0-006 REMEDIATION docstring
    paragraph above (module header) for the full TOCTOU-fix rationale; the
    short version: POSIX now binds validation, mutation, and re-verification
    to ONE `os.O_NOFOLLOW`-opened descriptor
    (`_harden_target_root_post_move_posix()`); Windows keeps the necessarily
    pathname-based `crypto._harden_windows_acl` call but narrows (never
    fully eliminates -- an accepted residual, matching `repair.py`'s own
    documented posture) the window around it with pre/post-harden `lstat()`
    identity checks (`_harden_target_root_post_move_windows()`).

    Never raises: every failure mode (a detected swap, an OSError
    opening/(l)stat-ing the path, a chmod/ACL failure) is caught and
    reflected via `hardening_verified=False` in the returned decision, never
    propagated -- consistent with this module's "never raises for an
    expected failure mode" discipline. Returns a `TargetHardeningDecision`
    unconditionally; the caller (`execute_cutover()`) decides whether to
    notify an `audit_emitter`.
    """
    try:
        entry_lstat = os.lstat(target_root)
    except OSError as exc:
        return TargetHardeningDecision(
            target_root=target_root,
            was_already_owner_only=False,
            hardening_attempted=False,
            hardening_verified=False,
            detail=(
                f"{target_root} could not be lstat'd immediately after the move "
                f"({exc}); post-move hardening skipped, never attempted"
            ),
        )

    if sys.platform == "win32":  # pragma: no cover - Windows only
        return _harden_target_root_post_move_windows(target_root, entry_lstat)
    return _harden_target_root_post_move_posix(target_root, entry_lstat)


def _harden_target_root_post_move_posix(target_root: Path, entry_lstat: os.stat_result) -> TargetHardeningDecision:
    """POSIX lane of `_harden_target_root_post_move()` (SEC-CORTEXUI-9.13.0-006).
    Mirrors `repair.py::apply_repairs()`'s POSIX branch: ONE
    `os.O_NOFOLLOW | os.O_DIRECTORY`-opened descriptor is used for the
    owner-only check, the chmod, and the re-verify, with an
    `st_dev`/`st_ino` identity comparison against `entry_lstat` guarding the
    open itself -- so a symlink (or any other node) swapped into
    `target_root` between the caller's `os.lstat()` and this function's
    `os.open()` is rejected outright (`ELOOP` on a symlinked final
    component, or an explicit identity mismatch for a non-symlink swap)
    rather than silently opened, stat'd, or chmod'd.
    """
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(str(target_root), open_flags)
    except OSError as exc:
        return TargetHardeningDecision(
            target_root=target_root,
            was_already_owner_only=False,
            hardening_attempted=False,
            hardening_verified=False,
            detail=(
                f"{target_root} could not be opened O_NOFOLLOW for hardening "
                f"({exc}); possibly swapped for a symlink since the move -- "
                "refusing to harden"
            ),
        )
    try:
        opened_st = os.fstat(fd)
        if (opened_st.st_dev, opened_st.st_ino) != (entry_lstat.st_dev, entry_lstat.st_ino):
            return TargetHardeningDecision(
                target_root=target_root,
                was_already_owner_only=False,
                hardening_attempted=False,
                hardening_verified=False,
                detail=(
                    f"{target_root} identity changed between the post-move check "
                    "and the hardening open -- refusing to harden a swapped node"
                ),
            )
        if (stat.S_IMODE(opened_st.st_mode) & 0o077) == 0:
            return TargetHardeningDecision(
                target_root=target_root,
                was_already_owner_only=True,
                hardening_attempted=False,
                hardening_verified=True,
                detail=f"{target_root} was already owner-only after the move; no repair needed",
            )
        try:
            os.fchmod(fd, 0o700)
        except OSError:
            pass  # reflected below via the re-verify, never raised
        verify_st = os.fstat(fd)
        verified = (stat.S_IMODE(verify_st.st_mode) & 0o077) == 0
        return TargetHardeningDecision(
            target_root=target_root,
            was_already_owner_only=False,
            hardening_attempted=True,
            hardening_verified=verified,
            detail=(
                f"{target_root} retained the legacy tree's original permission bits "
                "after the move; owner-only hardening "
                + ("succeeded" if verified else "was attempted but verification still failed")
            ),
        )
    finally:
        os.close(fd)


def _harden_target_root_post_move_windows(
    target_root: Path, entry_lstat: os.stat_result
) -> TargetHardeningDecision:
    """Windows lane of `_harden_target_root_post_move()` (SEC-CORTEXUI-9.13.0-006).
    Mirrors `repair.py::apply_repairs()`'s Windows branch's ACCEPTED-RESIDUAL
    narrowing measure: a pathname-based `verify_owner_only()` pre-check,
    then a pre-harden and a post-harden re-`lstat()` identity check
    bracketing the (necessarily pathname-based -- no fd/handle-based ACL
    primitive is available without a hard `pywin32` dependency this
    base-path module deliberately avoids) `_harden_windows_acl()` call.
    Detects -- without fully preventing -- a node swap in either sub-window;
    a detected swap is reflected as `hardening_verified=False`, never
    silently certified as hardened even if the replacement object happens
    to also read back as owner-only.
    """
    if _recovery.verify_owner_only(target_root):
        return TargetHardeningDecision(
            target_root=target_root,
            was_already_owner_only=True,
            hardening_attempted=False,
            hardening_verified=True,
            detail=f"{target_root} was already owner-only after the move; no repair needed",
        )

    try:
        pre_harden_lstat = os.lstat(target_root)
    except OSError as exc:
        return TargetHardeningDecision(
            target_root=target_root,
            was_already_owner_only=False,
            hardening_attempted=False,
            hardening_verified=False,
            detail=f"{target_root} vanished before hardening could begin ({exc})",
        )
    reparse_before = bool(getattr(entry_lstat, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
    reparse_now = bool(getattr(pre_harden_lstat, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
    identity_changed = (
        reparse_now
        or reparse_before != reparse_now
        or (pre_harden_lstat.st_ino, pre_harden_lstat.st_dev) != (entry_lstat.st_ino, entry_lstat.st_dev)
    )
    if identity_changed:
        return TargetHardeningDecision(
            target_root=target_root,
            was_already_owner_only=False,
            hardening_attempted=False,
            hardening_verified=False,
            detail=(
                f"{target_root} identity changed between the post-move check and "
                "hardening -- refusing to harden a swapped node"
            ),
        )

    from ..crypto import _harden_windows_acl

    _harden_windows_acl(target_root, is_dir=True)

    try:
        post_harden_lstat = os.lstat(target_root)
    except OSError as exc:
        return TargetHardeningDecision(
            target_root=target_root,
            was_already_owner_only=False,
            hardening_attempted=True,
            hardening_verified=False,
            detail=f"{target_root} vanished during hardening ({exc})",
        )
    reparse_after = bool(getattr(post_harden_lstat, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
    identity_changed_during_harden = (
        reparse_after
        or (post_harden_lstat.st_ino, post_harden_lstat.st_dev) != (pre_harden_lstat.st_ino, pre_harden_lstat.st_dev)
    )
    if identity_changed_during_harden:
        return TargetHardeningDecision(
            target_root=target_root,
            was_already_owner_only=False,
            hardening_attempted=True,
            hardening_verified=False,
            detail=(
                f"{target_root} identity changed during hardening -- a swap may "
                "have occurred; not certifying as hardened"
            ),
        )

    verified = _recovery.verify_owner_only(target_root)
    return TargetHardeningDecision(
        target_root=target_root,
        was_already_owner_only=False,
        hardening_attempted=True,
        hardening_verified=verified,
        detail=(
            f"{target_root} retained the legacy tree's original permission bits "
            "after the move; owner-only hardening "
            + ("succeeded" if verified else "was attempted but verification still failed")
        ),
    )


def detect(legacy_root: Path, target_root: Path) -> LegacyMigrationStatus:
    """Read-only detection: does legacy data exist, does target data exist,
    do they conflict. Never mutates anything -- calls only `_scan_tree()`
    (stat/rglob reads) and `Path.exists()`."""
    legacy_manifest = _scan_tree(legacy_root)
    target_manifest = _scan_tree(target_root)
    legacy_has_data = bool(legacy_manifest)
    target_has_data = bool(target_manifest)
    conflict = legacy_has_data and target_has_data
    already_migrated = (not legacy_has_data) and target_has_data

    if conflict:
        reason = (
            "both the legacy location and the target location contain data; "
            "refusing to guess which is authoritative -- resolve manually, "
            "then re-run"
        )
    elif not legacy_has_data and not target_has_data:
        reason = "no legacy data found at the legacy location; nothing to migrate"
    elif already_migrated:
        reason = (
            "the target location already has data and the legacy location has "
            "none; migration already complete (or was never needed)"
        )
    else:
        reason = "legacy data found; target location is empty or absent; safe to migrate"

    return LegacyMigrationStatus(
        platform_applicable=True,
        legacy_root=legacy_root,
        target_root=target_root,
        legacy_exists=legacy_root.exists(),
        legacy_has_data=legacy_has_data,
        target_exists=target_root.exists(),
        target_has_data=target_has_data,
        conflict=conflict,
        already_migrated=already_migrated,
        reason=reason,
    )


def dry_run(legacy_root: Path, target_root: Path) -> DryRunResult:
    """Read-only plan preview. Guaranteed to mutate NOTHING -- built entirely
    from `detect()`'s, `_scan_tree()`'s, and `_find_symlinks()`'s read-only
    results; performs no write, no directory creation, no backup.

    Finding 2 (SEC-CORTEXUI-9.13.0-005): also surfaces whether a REAL
    cutover of this legacy tree would be refused as `symlink_rejected`
    (`contains_symlinks`/`symlinked_files`) -- reported, not enforced, since
    `dry_run()` never mutates or aborts anything regardless."""
    status = detect(legacy_root, target_root)
    files = tuple(sorted(_scan_tree(legacy_root))) if status.legacy_has_data else ()
    symlinks = _find_symlinks(legacy_root) if status.legacy_has_data else ()
    message = status.reason
    if symlinks:
        message = (
            f"{status.reason}; WARNING: the legacy tree contains {len(symlinks)} "
            "symlink(s) -- a real cutover would be REFUSED (symlink_rejected) "
            "rather than migrated, see contains_symlinks/symlinked_files"
        )
    return DryRunResult(
        status=status,
        would_migrate_files=files,
        would_migrate_count=len(files),
        message=message,
        contains_symlinks=bool(symlinks),
        symlinked_files=symlinks,
    )


def _unique_sibling(base: Path, label: str) -> Path:
    """A not-yet-existing path `<base.parent>/<base.name>.<label>-<UTC stamp>`
    (with a numeric suffix on the rare same-second collision) -- the same
    timestamped-sibling-directory convention `orphans.py`'s quarantine path
    and `recover.py`'s backup-retention paths already use elsewhere in this
    codebase, not a new naming scheme."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = base.parent / f"{base.name}.{label}-{stamp}"
    suffix = 1
    while candidate.exists():
        candidate = base.parent / f"{base.name}.{label}-{stamp}-{suffix}"
        suffix += 1
    return candidate


def _atomic_directory_move(src: Path, dst: Path) -> str:
    """Move `src` -> `dst`. `dst` MUST NOT already exist (the caller is
    responsible for backing up/relocating anything currently there first).
    Returns `"rename"` or `"copy-verify-swap"` indicating which strategy
    succeeded -- see this module's docstring's ATOMICITY section for the
    full contract. Raises `LegacyMigrationVerificationError` (never any
    other exception type) if the staged copy does not match `src`'s
    manifest before the swap -- `dst` is guaranteed untouched in that case.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(str(src), str(dst))
        return "rename"
    except OSError:
        pass  # cross-device or platform-specific rename restriction -- fall back

    tmp = _unique_sibling(dst, "migrating")
    shutil.copytree(str(src), str(tmp))
    src_manifest = _scan_tree(src)
    tmp_manifest = _scan_tree(tmp)
    if tmp_manifest != src_manifest:
        shutil.rmtree(str(tmp), ignore_errors=True)
        raise LegacyMigrationVerificationError(
            f"staged copy of {src} did not match the source manifest before "
            f"the swap (copied {len(tmp_manifest)} file(s), expected "
            f"{len(src_manifest)}); aborting without touching {dst}"
        )
    os.replace(str(tmp), str(dst))
    return "copy-verify-swap"


def execute_rollback(target_root: Path, backup_path: "Path | None") -> RollbackResult:
    """Restore `target_root` from a backup previously taken by
    `execute_cutover()`. Standalone and independently callable -- not only
    an internal helper -- so a caller can retry recovery later (e.g. after a
    crash left a backup on disk but no in-process `CutoverResult` to consult).

    If `target_root` currently exists, it is quarantined (moved aside, never
    deleted) to `<target_root>.failed-cutover-<UTC stamp>` BEFORE the backup
    is restored -- preserving whatever partial/suspect state triggered the
    rollback for forensics, matching `orphans.py`'s quarantine-not-delete
    default. Never raises: any `OSError` during either step is caught and
    returned as `RollbackResult(ok=False, outcome="failed", ...)` with the
    backup left untouched at `backup_path` for manual recovery.
    """
    if backup_path is None or not backup_path.exists():
        return RollbackResult(
            ok=False,
            outcome="no_backup",
            target_root=target_root,
            backup_path=backup_path,
            quarantined_path=None,
            message="no backup is available to roll back to",
            error=None if backup_path is None else f"backup path {backup_path} does not exist",
        )

    quarantined_path: "Path | None" = None
    try:
        if target_root.exists():
            quarantined_path = _unique_sibling(target_root, "failed-cutover")
            os.rename(str(target_root), str(quarantined_path))
        os.rename(str(backup_path), str(target_root))
    except OSError as exc:
        return RollbackResult(
            ok=False,
            outcome="failed",
            target_root=target_root,
            backup_path=backup_path,
            quarantined_path=quarantined_path,
            message=(
                "CRITICAL: rollback itself failed; manual intervention required "
                f"(backup preserved at {backup_path})"
            ),
            error=str(exc),
        )

    return RollbackResult(
        ok=True,
        outcome="restored",
        target_root=target_root,
        backup_path=backup_path,
        quarantined_path=quarantined_path,
        message=(
            f"restored {target_root} from backup at {backup_path}"
            + (f"; suspect prior state quarantined at {quarantined_path}" if quarantined_path else "")
        ),
    )


def execute_cutover(
    legacy_root: Path,
    target_root: Path,
    backup_parent: Path,
    *,
    audit_emitter: "Callable[[TargetHardeningDecision], None] | None" = None,
) -> CutoverResult:
    """The mutating migration flow: verify-before-copy, backup-before-mutate,
    atomic move, verify-after-copy, rollback-on-failure -- matching
    `cortex/recover.py`'s UI-01g destructive-ordering discipline (see this
    module's docstring). Never raises for an expected failure mode; always
    returns a typed `CutoverResult`.

    `audit_emitter` (Finding 1, SEC-CORTEXUI-9.13.0-004): optional,
    injectable callable invoked with the post-move `TargetHardeningDecision`
    ONLY when hardening was actually needed (i.e. `target_root` was not
    already owner-only) -- an already-compliant target has no "unsafe mode"
    to report per governing §18.2, so the emitter is not called for it. A
    failing/unavailable emitter is swallowed (best-effort) and never turns a
    successful migration into a failure. Default `None` is a silent no-op;
    `CutoverResult.hardening_applied`/`repair_decision` are populated
    regardless of whether an emitter is supplied.
    """
    with _target_install_lock(target_root) as held:
        result = _cutover_core(legacy_root, target_root, backup_parent, lock_held=held)
    _emit_hardening_event(result, audit_emitter)
    return result


@contextmanager
def _target_install_lock(target_root: Path):
    """ISS-MACOSMIGRATELOCK-9.13.0-001: the sibling install lock of `target_root` (the one `paths.data_dir()` and
    `recover.safe_remove_data_dir()` hold) across the whole decide-and-act span of a cutover, so an opener or a
    purge of the same segment cannot interleave with the conflict check, the move-aside, the move, the
    verification or the hardening. A cutover requires this lock. The lock
    is NOT re-entrant: nothing inside the span may call `paths.data_dir()` for the same segment, which is why
    the audit emitter (a SIEM write through the control store) runs AFTER the lock is released."""
    with _install_lock.acquire_install_guard_lock(
        target_root,
        lock_file=_install_lock.sibling_lock_path(target_root),
        create_lock_parent=True,
    ) as held:
        yield held


def _cutover_core(
    legacy_root: Path, target_root: Path, backup_parent: Path, *, lock_held: bool
) -> CutoverResult:
    """Verify and move the legacy store while holding the target install lock."""
    if not lock_held:
        return CutoverResult(
            ok=False,
            outcome="failed",
            legacy_root=legacy_root,
            target_root=target_root,
            backup_path=None,
            moved_files=0,
            message="Could not lock the target Cortex store. Wait for other operations to finish and retry.",
        )
    status = detect(legacy_root, target_root)

    if not status.legacy_has_data:
        return CutoverResult(
            ok=True,
            outcome="no_legacy_data",
            legacy_root=legacy_root,
            target_root=target_root,
            backup_path=None,
            moved_files=0,
            message=status.reason,
        )

    if status.conflict:
        return CutoverResult(
            ok=False,
            outcome="conflict_abort",
            legacy_root=legacy_root,
            target_root=target_root,
            backup_path=None,
            moved_files=0,
            message=status.reason,
        )

    # Stage 1: verify-before-copy -- confirm the legacy tree is fully
    # enumerable before anything is touched. An unreadable entry raises
    # OSError from rglob()/stat() inside _scan_tree(); caught here so a
    # permission problem on the legacy side aborts cleanly with nothing
    # mutated, rather than failing mid-copy.
    try:
        legacy_manifest = _scan_tree(legacy_root)
    except OSError as exc:
        return CutoverResult(
            ok=False,
            outcome="failed",
            legacy_root=legacy_root,
            target_root=target_root,
            backup_path=None,
            moved_files=0,
            message="legacy data could not be read; aborting before any mutation",
            error=str(exc),
        )

    # Finding 2 (SEC-CORTEXUI-9.13.0-005, P3), still part of Stage 1's
    # verify-before-copy: reject the cutover outright if the legacy tree
    # contains ANY symlink, on either the rename or copy-verify-swap
    # strategy -- this runs BEFORE either is attempted (and before Stage 2's
    # backup), so a rejection here leaves everything completely untouched.
    # Megumi's preferred remediation (fail closed, typed outcome) over
    # passing symlinks=True to shutil.copytree(), which would only affect
    # the fallback path and still leave the symlink itself as trusted data.
    symlinks = _find_symlinks(legacy_root)
    if symlinks:
        preview = ", ".join(symlinks[:5]) + ("..." if len(symlinks) > 5 else "")
        return CutoverResult(
            ok=False,
            outcome="symlink_rejected",
            legacy_root=legacy_root,
            target_root=target_root,
            backup_path=None,
            moved_files=0,
            message=(
                f"legacy tree at {legacy_root} contains {len(symlinks)} symlink(s) "
                f"({preview}); refusing to migrate a tree containing symlinks "
                "(SEC-CORTEXUI-9.13.0-005) -- nothing mutated"
            ),
        )

    # Stage 2: backup-before-mutate -- move aside whatever currently occupies
    # target_root (per the conflict check above, this can only be an empty
    # directory or absent -- a NON-empty target already aborted as a
    # conflict) so the final swap's destination is guaranteed clear.
    backup_path: "Path | None" = None
    if target_root.exists():
        try:
            _recovery.ensure_owner_only_dir(backup_parent)
            backup_path = _unique_sibling(backup_parent / target_root.name, "backup")
            os.rename(str(target_root), str(backup_path))
        except OSError as exc:
            return CutoverResult(
                ok=False,
                outcome="failed",
                legacy_root=legacy_root,
                target_root=target_root,
                backup_path=None,
                moved_files=0,
                message="could not back up the existing target location before mutating; nothing changed",
                error=str(exc),
            )

    # Stage 3: atomic move legacy -> target, then verify-after-copy. Any
    # failure here (including a verification mismatch) triggers rollback to
    # the Stage 2 backup when one exists.
    try:
        strategy = _atomic_directory_move(legacy_root, target_root)
        moved_manifest = _scan_tree(target_root)
        if moved_manifest != legacy_manifest:
            raise LegacyMigrationVerificationError(
                f"post-move verification mismatch at {target_root} "
                f"(found {len(moved_manifest)} file(s), expected {len(legacy_manifest)})"
            )
    except Exception as exc:
        if backup_path is not None:
            rb = execute_rollback(target_root, backup_path)
            outcome = "rolled_back" if rb.ok else "failed"
            message = (
                f"cutover failed ({exc}); {rb.message}"
                if rb.ok
                else f"cutover failed ({exc}); ROLLBACK ALSO FAILED -- manual intervention required ({rb.message})"
            )
        else:
            outcome = "failed"
            message = f"cutover failed ({exc}); no backup existed to roll back to"
        return CutoverResult(
            ok=False,
            outcome=outcome,
            legacy_root=legacy_root,
            target_root=target_root,
            backup_path=backup_path,
            moved_files=0,
            message=message,
            error=str(exc),
        )

    if strategy == "copy-verify-swap":
        # Keep the original until the published destination passes verification.
        shutil.rmtree(str(legacy_root), ignore_errors=True)

    # Finding 1 (SEC-CORTEXUI-9.13.0-004, P2): post-move owner-only hardening
    # pass over target_root -- see _harden_target_root_post_move()'s own
    # docstring. Runs for every successful cutover regardless of strategy;
    # a hardening failure never demotes a successful migration (fail-soft,
    # matching ensure_owner_only_dir()'s own posture) -- the decision is
    # always surfaced honestly on the result instead.
    repair_decision = _harden_target_root_post_move(target_root)

    return CutoverResult(
        ok=True,
        outcome="migrated",
        legacy_root=legacy_root,
        target_root=target_root,
        backup_path=backup_path,
        moved_files=len(moved_manifest),
        message=f"migrated {len(moved_manifest)} file(s) from the legacy location via {strategy}",
        hardening_applied=repair_decision.hardening_attempted,
        repair_decision=repair_decision,
    )


def _emit_hardening_event(
    result: CutoverResult,
    audit_emitter: "Callable[[TargetHardeningDecision], None] | None",
) -> None:
    """Invoke `audit_emitter` with the post-move `TargetHardeningDecision` ONLY when hardening was actually
    needed (the decision on `result.repair_decision`). Runs after the install lock is released. A failing
    emitter is swallowed with a visible `warnings.warn` and never fails a successful migration."""
    repair_decision = result.repair_decision
    target_root = result.target_root
    if not (
        result.ok
        and result.outcome == "migrated"
        and repair_decision is not None
        and repair_decision.hardening_attempted
        and audit_emitter is not None
    ):
        return
    try:
        audit_emitter(repair_decision)
    except Exception as exc:
        # v9.13.0 UI-17 carry (Megumi non-blocking observation on
        # SEC-CORTEXUI-9.13.0-004): a swallowed audit_emitter failure
        # used to be perfectly silent. Emit a visible, non-fatal
        # `warnings.warn()` instead -- the SAME mechanism (not merely
        # the same "spirit") `recovery.ensure_owner_only_dir()` uses
        # for its own best-effort/never-fatal posture, and REQUIRED
        # here rather than the stdlib console-output builtin: this
        # module's own `test_migrate_module_has_no_print_or_sys_exit`
        # static contract test (COMPUTE/RENDER RULING, module
        # docstring) forbids that builtin's call syntax anywhere in
        # this file's source. Still NEVER re-raised: a failing audit
        # sink must never fail a successful migration.
        warnings.warn(
            f"audit_emitter failed for system.integrity_drift "
            f"({target_root}); the migration itself succeeded, but "
            f"this hardening event was not recorded to siem_events "
            f"({exc})",
            stacklevel=2,
        )


# ---------------------------------------------------------------------------
# Platform-gated public entry points
# ---------------------------------------------------------------------------


def _not_applicable_status(platform_name: str) -> LegacyMigrationStatus:
    return LegacyMigrationStatus(
        platform_applicable=False,
        legacy_root=None,
        target_root=None,
        legacy_exists=False,
        legacy_has_data=False,
        target_exists=False,
        target_has_data=False,
        conflict=False,
        already_migrated=False,
        reason=_NOT_MACOS_REASON.format(platform=platform_name),
    )


def run_detect(
    repo_root: "str | Path",
    config: "dict | None" = None,
    *,
    platform_name: "str | None" = None,
) -> LegacyMigrationStatus:
    """Platform-gated `detect()`. Returns a typed `platform_applicable=False`
    status (never raises, touches no filesystem path) on any non-macOS
    platform."""
    resolved_platform = sys.platform if platform_name is None else platform_name
    if not is_macos(resolved_platform):
        return _not_applicable_status(resolved_platform)
    return detect(legacy_root_for(repo_root, config), target_root_for(repo_root, config))


def run_dry_run(
    repo_root: "str | Path",
    config: "dict | None" = None,
    *,
    platform_name: "str | None" = None,
) -> DryRunResult:
    """Platform-gated `dry_run()`. Returns a typed no-op result (never
    raises, touches no filesystem path) on any non-macOS platform."""
    resolved_platform = sys.platform if platform_name is None else platform_name
    if not is_macos(resolved_platform):
        status = _not_applicable_status(resolved_platform)
        return DryRunResult(status=status, would_migrate_files=(), would_migrate_count=0, message=status.reason)
    return dry_run(legacy_root_for(repo_root, config), target_root_for(repo_root, config))


def run_cutover(
    repo_root: "str | Path",
    config: "dict | None" = None,
    *,
    platform_name: "str | None" = None,
    backup_parent: "Path | None" = None,
    audit_emitter: "Callable[[TargetHardeningDecision], None] | None" = None,
) -> CutoverResult:
    """Platform-gated `execute_cutover()`. Returns a typed
    `outcome="not_applicable"` result (`ok=True` -- nothing was expected to
    happen and nothing did; never raises, touches no filesystem path) on any
    non-macOS platform. `backup_parent` defaults to a sibling of the
    resolved target root (`<target_root's parent>/dzp-cortex-legacy-migration-backups`)
    when not supplied. `audit_emitter` is forwarded verbatim to
    `execute_cutover()` -- see that function's docstring (Finding 1,
    SEC-CORTEXUI-9.13.0-004); the future launcher task that wires this
    migration to a live caller passes its own `audit.record_event`-bound
    closure here.
    """
    resolved_platform = sys.platform if platform_name is None else platform_name
    if not is_macos(resolved_platform):
        return CutoverResult(
            ok=True,
            outcome="not_applicable",
            legacy_root=None,
            target_root=None,
            backup_path=None,
            moved_files=0,
            message=_NOT_MACOS_REASON.format(platform=resolved_platform),
        )
    legacy_root = legacy_root_for(repo_root, config)
    target_root = target_root_for(repo_root, config)
    if backup_parent is None:
        backup_parent = target_root.parent / "dzp-cortex-legacy-migration-backups"
    # ISS-MACOSMIGRATELOCK-9.13.0-001: the lock spans the cutover AND the marker write (a migrated install is
    # never visible to a `data_dir()` opener without its marker); the audit emitter runs after it is released.
    with _target_install_lock(target_root) as held:
        result = _cutover_core(legacy_root, target_root, backup_parent, lock_held=held)
        if result.outcome == "migrated":
            # ISS-MARKERMIGRATECONFLICT-9.13.0-001: `execute_cutover()`'s Stage 2
            # backs target_root's pre-existing marker away with the rest of the
            # directory it backs up, so target_root has NO marker immediately
            # after the atomic move (and may even have physically inherited a
            # stray marker file from the legacy tree, carried over by the
            # whole-directory rename/copy -- see `write_live_marker()`'s own
            # docstring). Force a correct, fresh `kind="live"` marker onto the
            # now-migrated target_root -- a migrated install is always live,
            # never throwaway, regardless of what (if anything) either side
            # carried into this call.
            _install_marker.write_live_marker(target_root, repo_root=repo_root, config=config)
    _emit_hardening_event(result, audit_emitter)
    return result


def run_rollback(
    repo_root: "str | Path",
    config: "dict | None" = None,
    *,
    platform_name: "str | None" = None,
    backup_path: "Path | None",
) -> RollbackResult:
    """Platform-gated `execute_rollback()`. Returns a typed
    `outcome="not_applicable"` result (`ok=True`; never raises, touches no
    filesystem path) on any non-macOS platform."""
    resolved_platform = sys.platform if platform_name is None else platform_name
    if not is_macos(resolved_platform):
        return RollbackResult(
            ok=True,
            outcome="not_applicable",
            target_root=None,
            backup_path=backup_path,
            quarantined_path=None,
            message=_NOT_MACOS_REASON.format(platform=resolved_platform),
        )
    return execute_rollback(target_root_for(repo_root, config), backup_path)
