"""Resolve external Cortex data locations.

This module is the single source of truth for live Cortex data paths.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
import threading
from pathlib import Path
import warnings

from .errors import (
    CortexDataDirVanishedError,
    DataDirRepoRootMissingError,
    PytestDataDirIsolationError,
    PytestDefaultRootUnisolatedError,
    PytestLeaseIsolationError,
    PytestMirrorDirIsolationError,
    PytestPrimaryLedgerIsolationError,
    UnsafePathError,
)


_SYNC_TOKENS = ("onedrive", "dropbox", "google drive", "icloud")


_INSTALL_GROUP_RE = re.compile(r"[^a-z0-9._-]+")


def install_id(repo_root: str | Path) -> str:
    abspath = str(Path(repo_root).resolve()).lower()
    return hashlib.sha256(abspath.encode("utf-8")).hexdigest()[:12]


def _sanitize_group(raw: str) -> str:
    """Normalize an install-group label to a safe, portable directory name.

    The allowed-char class keeps '.', so a label of "." or ".." (or any all-dot
    label) would otherwise survive and let data_dir() resolve OUTSIDE the intended
    `.../dzp-cortex/<segment>` boundary (path traversal). Reject those explicitly.
    """
    cleaned = _INSTALL_GROUP_RE.sub("-", raw.strip().lower()).strip("-").strip(".")
    cleaned = cleaned[:64]
    if not cleaned or set(cleaned) <= {"."}:
        return ""
    return cleaned


def config_has_isolation_signal(config: "dict | None") -> bool:
    """True when the caller-supplied `config` dict alone (never the
    environment) already carries a truthy `config['data_dir']`/
    `config['install_group']`. This is the CONFIG-ONLY half of
    `has_isolation_signal()` (below), factored out into its own function
    rather than left inline so it has exactly one implementation, callable
    on its own by a caller that deliberately must NOT also honor the
    environment-variable signal.

    ISS-TESTLIVECONTROLWRITE-9.13.0-001 (AMD10-57 step 2 remediation F1,
    v9.13.0): `cortex_ui.service.app.create_app()`'s own eager
    `AmbientServiceConfigError` guard has two branches -- branch (1) is
    config-only BY DESIGN (R2's own binding condition: branch (1) must NOT
    become true merely because an env var is present outside pytest, since
    that would reopen the hole for a non-pytest script that has
    `DZP_CORTEX_DATA_DIR` set in its environment but never consumes it) and
    branch (2) requires pytest AND an isolation signal (env OR config).
    Before this fix, branch (1) hand-copied this config-only check inline
    instead of calling a shared helper -- a second, independently
    maintained copy of the same two `dict.get()` calls, and exactly the
    drift risk `cortex_ui.launcher._launcher_dir()`'s own docstring already
    warns about for a related precedence rule
    (`CODE-DATADIRPRECEDENCE-9.13.0-001`). Branch (1) now calls this
    function directly; `has_isolation_signal()` (below) also calls it for
    its own config-half, so the config-key check itself has a single
    implementation shared by both guard branches -- while branch (1)
    correctly still does NOT gain the environment-variable check
    `has_isolation_signal()` also performs, since R2 requires branch (1) to
    stay config-only.
    """
    config = config or {}
    return bool(config.get("data_dir") or config.get("install_group"))


def has_isolation_signal(config: "dict | None") -> bool:
    """True when an explicit data_dir/install_group isolation signal is
    present -- either `DZP_CORTEX_DATA_DIR`/`DZP_CORTEX_INSTALL_GROUP` set in
    the environment, or `config['data_dir']`/`config['install_group']` set by
    the caller. Presence-only (matches this function's pre-existing callers'
    own documented limits): does not check whether an env value is actually
    CONSUMED by any downstream resolver (`data_dir()` itself only reads
    `config['data_dir']`, never the env var's value directly -- see that
    function's own docstring), and does not itself check whether pytest is
    active.

    ISS-TESTLIVECONTROLWRITE-9.13.0-001 (AMD10-57 step 2, v9.13.0): factored
    out of `_guard_pytest_unisolated()` (below, unchanged behavior) so
    `cortex_ui.service.app.create_app()`'s own, separate, eager
    `AmbientServiceConfigError` guard can reuse the EXACT SAME predicate
    rather than hand-copying it a second time -- two independently
    maintained copies of this check is exactly the kind of divergence risk
    `cortex_ui.launcher._launcher_dir()`'s own docstring already warns
    about for a related precedence rule (`CODE-DATADIRPRECEDENCE-9.13.0-001`).

    Remediation F1 (AMD10-57 step 2 post-impl review): the config-only half
    of this check is now delegated to `config_has_isolation_signal()`
    (above) rather than repeated inline here, so that helper is the single
    source of truth for "does this config dict alone carry an isolation
    signal" -- consumed both by this function's own env-or-config check and,
    directly, by `create_app()`'s config-only branch (1).
    """
    if os.environ.get("DZP_CORTEX_DATA_DIR") or os.environ.get("DZP_CORTEX_INSTALL_GROUP"):
        return True
    return config_has_isolation_signal(config)


def _guard_pytest_unisolated(config: dict) -> None:
    """A6.1 (`ISS-KEYRINGFLOOD-9.13.0-001`): fail closed, with a distinctly
    named exception (see `PytestDataDirIsolationError`'s own docstring for why
    it must not be `UnsafePathError`), when a pytest run is active and the
    caller has given `resolve_install_segment()`/`data_dir()` no explicit
    isolation. Signal strengthened per Megumi plan-review ruling (a) from
    `PYTEST_CURRENT_TEST` (unset at collection time) to `"pytest" in
    sys.modules` (true from collection through the whole session).

    Near-zero legitimate cost in-suite: the `tests/conftest.py` autouse
    fixture (A6.1b) pins `DZP_CORTEX_DATA_DIR` before any test body runs, so
    this guard is exempted for every normal in-suite test before it could
    ever fire; it exists as defense-in-depth for a caller that reaches this
    module without going through that fixture.

    ISS-TESTLIVECONTROLWRITE-9.13.0-001 (AMD10-57 step 2): the isolation-
    signal check itself now delegates to `has_isolation_signal()` (above) --
    a pure refactor, byte-for-byte the same two conditions this function
    always evaluated, zero behavior change.
    """
    if "pytest" not in sys.modules:
        return
    if has_isolation_signal(config):
        return
    raise PytestDataDirIsolationError(
        "Cortex data_dir()/resolve_install_segment() called while a pytest run "
        "is active, with no DZP_CORTEX_DATA_DIR/DZP_CORTEX_INSTALL_GROUP env "
        "override and no explicit config['data_dir']/config['install_group']. "
        "This is the exact condition that flooded the real OS Cortex data "
        "directory with thousands of tmp_path-repo installs "
        "(ISS-KEYRINGFLOOD-9.13.0-001, 5,353 dirs / 41.4 GB measured). Fix: "
        "ensure this call goes through the tests/conftest.py autouse fixture "
        "that pins DZP_CORTEX_DATA_DIR to a tmp_path_factory root, or pass an "
        "explicit data_dir/install_group in config for a test that "
        "intentionally exercises the shared-brain mechanism."
    )


def resolve_install_segment(repo_root: str | Path, config: dict | None = None) -> str:
    """
    Return the directory segment used under <os-data-root>/dzp-cortex/<segment>.

    BUG-CORTEX-001 (v9.3.0): first-class shared-brain mechanism for parent +
    nested-submodule installs. By default each repo keys on
    sha256(repo_abspath)[:12], so a parent and a nested submodule each get a
    SEPARATE brain. Setting an `install_group` (config key `install_group:` or the
    env var DZP_CORTEX_INSTALL_GROUP) to the SAME plain label in two+ installs makes
    them resolve to the SAME data dir - WITHOUT committing an absolute machine path
    (the prior only-lever, which leaked a username/path and broke portability).

    Precedence: env DZP_CORTEX_INSTALL_GROUP > config['install_group'] > per-repo hash.

    A6.1 (`ISS-KEYRINGFLOOD-9.13.0-001`): guarded by `_guard_pytest_unisolated()`
    -- see that function's docstring. Applies here (and transitively in
    `data_dir()`'s default-resolution branch, which calls this function) rather
    than in `data_dir()`'s explicit-override branch, which never reaches this
    function at all.
    """
    config = config or {}
    _guard_pytest_unisolated(config)
    group = os.environ.get("DZP_CORTEX_INSTALL_GROUP") or str(config.get("install_group") or "")
    sanitized = _sanitize_group(group)
    if sanitized:
        return sanitized
    return install_id(repo_root)


def index_scope(repo_root: str | Path, config: dict | None = None) -> str:
    """
    Storage namespace for a SHARED brain (BUG-CORTEX-005, v9.3.0).

    Returns "" (NO namespacing - byte-identical legacy behavior, no DB migration)
    UNLESS this install opts into a shared store via `install_group` /
    DZP_CORTEX_INSTALL_GROUP, or `shared_index: true` in brain.config.yaml. When a
    store is shared across 2+ installs, source keys MUST be install-scoped or files
    with the same relative path collide: `delete_by_source(rel)` + the source_state
    PRIMARY KEY would let one install's protected docs (dev-notes.md,
    security-review.md, domain.record.md) clobber another's. When sharing is on we
    return the per-repo install_id so each install occupies a distinct namespace and
    a true union of all installs' memory is possible.
    """
    config = config or {}
    group = os.environ.get("DZP_CORTEX_INSTALL_GROUP") or str(config.get("install_group") or "")
    shared = bool(_sanitize_group(group)) or bool(config.get("shared_index"))
    return install_id(repo_root) if shared else ""


def _os_data_root() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base)


def per_user_cortex_root() -> Path:
    """Public accessor for the per-user Cortex data root
    (`<os-data-root>/dzp-cortex`) -- the resolved containment boundary G2's
    sanctioned delete path (`cortex.recover.safe_remove_data_dir()`) checks
    every delete target against (AMD10-55, `ISS-LIVEDATADIRDELETE-9.13.0-001`).
    A pure path computation; never creates the directory and never raises."""
    return (_os_data_root() / "dzp-cortex").resolve()


# AMD10-55 batch 2 remediation round 4 (`ISS-LIVEDATADIRDELETE-9.13.0-001`,
# finding `ISS-TESTLIVEROOTDIR-9.13.0-001`): captured ONCE, at module import
# time -- i.e. before any pytest test body has had a chance to run a single
# `monkeypatch.setattr()`/`monkeypatch.setenv()` call. This is deliberately
# NOT re-read on every guard check: re-reading `_os_data_root()` live would
# be unable to distinguish "the real, never-touched machine value" from "a
# test legitimately redirected LOCALAPPDATA/XDG_DATA_HOME to its OWN safe
# tmp_path location" (e.g. `tests/brain/test_paths_config.py::
# test_default_data_dir_outside_repo`, which mocks `LOCALAPPDATA` itself) --
# both would read back as "whatever _os_data_root() currently returns" with
# no way to tell which one is which. Comparing against this frozen baseline
# instead makes that distinction: if the CURRENT value still equals the
# ORIGINAL value, nothing has redirected it -- pytest is running with the
# real root live. See `_guard_pytest_unisolated_default_root()` below.
#
# ORDERING CONTRACT (`SEC-DATADIRGUARD-9.13.0-P3-009`, Megumi re-review
# NEWID-H): this baseline is only trustworthy if THIS module is imported
# before anything in the pytest process redirects LOCALAPPDATA/XDG_DATA_HOME
# away from its real value -- if a future conftest/plugin change redirected
# the environment FIRST, this line would silently cache the REDIRECTED value
# as "true", and the guard below would then permanently no-op for the whole
# run with zero signal (the exact class of gap this guard's own docstring
# warns readers against). This is now a TESTED contract, not merely a
# convention: `tests/conftest.py` imports `cortex.paths` at MODULE level (not
# inside a fixture), which pytest executes at collection time for the ROOT
# conftest before ANY other file is collected or ANY fixture body runs --
# the earliest point pytest ever executes code in the whole session, before
# any monkeypatch-based env redirection could possibly happen (monkeypatch
# is a fixture; fixtures run only during a test's setup phase, strictly
# after collection). See `tests/brain/test_paths_import_order_contract.py`
# for the subprocess-level proof and the ONE residual this cannot close: an
# `LOCALAPPDATA`/`XDG_DATA_HOME` value that is ALREADY redirected in the OS
# environment before the Python interpreter itself starts (i.e. before
# `tests/conftest.py` gets a chance to run at all) is indistinguishable from
# a genuine machine value by any code running inside that same process --
# see `docs/guides/CORTEX_DATA_SAFETY.md` for the disclosed residual.
_TRUE_OS_DATA_ROOT_AT_IMPORT = _os_data_root()


def _guard_pytest_unisolated_default_root(resolved: Path, config: dict) -> None:
    """AMD10-55 batch 2 remediation round 4 (`ISS-LIVEDATADIRDELETE-9.13.0-001`,
    finding `ISS-TESTLIVEROOTDIR-9.13.0-001`): fail closed when a pytest run
    is active, `resolve_data_dir()`'s DEFAULT (non-override) branch resolved
    `resolved` inside the REAL, live per-user Cortex root, and nothing has
    redirected `_os_data_root()` away from its true process-start value.

    Deliberately CHECKS A DIFFERENT SIGNAL than `_guard_pytest_unisolated()`
    (which only requires ANY of `config['install_group']`/`config['data_dir']`/
    the two env vars to be present, regardless of whether the ROOT those
    hints apply under is itself safe): measured 2026-09-23, a test supplying
    only `config['install_group']` satisfied that guard while still writing
    directly into the live `%LOCALAPPDATA%\\dzp-cortex\\` root, because an
    `install_group` only selects the SEGMENT name -- it was never able to
    redirect the root itself. See `PytestDefaultRootUnisolatedError`'s own
    docstring for the full incident.

    Only meaningful for the default (non-override) branch -- an explicit
    `config['data_dir']` override is a caller-controlled, arbitrary location
    that this guard has no opinion about (matching `_assert_not_vanished()`'s
    own override-branch exemption, for the same reason)."""
    if "pytest" not in sys.modules:
        return
    current_root = (_os_data_root() / "dzp-cortex").resolve()
    true_root = (_TRUE_OS_DATA_ROOT_AT_IMPORT / "dzp-cortex").resolve()
    if current_root != true_root:
        # _os_data_root() (or the LOCALAPPDATA/XDG_DATA_HOME env var it
        # reads) has been redirected away from its true process-start value
        # -- isolated, whatever technique the caller used.
        return
    if resolved != true_root and not _is_relative_to(resolved, true_root):
        return
    raise PytestDefaultRootUnisolatedError(
        f"cortex.paths.resolve_data_dir() computed {resolved} -- inside the "
        f"REAL, live per-user Cortex root ({true_root}) -- via its DEFAULT "
        "(non-override) branch while a pytest run is active, and "
        "_os_data_root() was never redirected away from its true value. "
        "config['install_group']/config['data_dir'] presence alone does NOT "
        "satisfy this guard (ISS-TESTLIVEROOTDIR-9.13.0-001: an install_group "
        "only selects the segment name, never the root). Fix: redirect "
        "cortex.paths._os_data_root() (monkeypatch.setattr) or the "
        "LOCALAPPDATA/XDG_DATA_HOME environment variable it reads "
        "(monkeypatch.setenv) to a tmp_path root for this test, matching "
        "tests/brain/test_paths_vanished_tripwire.py's isolated_os_root "
        "fixture."
    )


def _looks_like_unc(raw: str) -> bool:
    return raw.startswith("\\\\") or bool(re.match(r"^//[^/]+/[^/]+", raw))


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _temp_dir_roots() -> list[Path]:
    """Known OS temp-directory roots. A6.1 (`ISS-KEYRINGFLOOD-9.13.0-001`):
    a repo whose root lives under one of these (most commonly a pytest
    `tmp_path` fixture, which by default nests under `tempfile.gettempdir()`)
    must never silently resolve `data_dir()` to a persistent
    `<os-data-root>/dzp-cortex/<hash>` install -- that resolution, repeated
    once per distinct temp path across thousands of unmocked test runs, is
    the confirmed, measured root cause of the flood (5,353 directories /
    41.4 GB). Best-effort: any root that cannot be resolved is skipped, never
    raised, since this is a defense-in-depth safety check, not a hard
    dependency on every one of these existing.
    """
    candidates: list[Path] = [Path(tempfile.gettempdir())]
    for var in ("TEMP", "TMP"):
        val = os.environ.get(var)
        if val:
            candidates.append(Path(val))
    if sys.platform != "win32":
        candidates.append(Path("/tmp"))
        candidates.append(Path("/var/tmp"))
    resolved: list[Path] = []
    for candidate in candidates:
        try:
            resolved.append(candidate.resolve())
        except OSError:
            continue
    return resolved


def validate_data_dir(path: Path, repo_root: str | Path, *, allow_unsafe: bool = False) -> None:
    repo = Path(repo_root).resolve()
    resolved = path.resolve()
    raw = str(path)
    lowered = str(resolved).lower()
    reasons: list[str] = []

    if _is_relative_to(resolved, repo):
        reasons.append("inside repository")
    if any(token in lowered for token in _SYNC_TOKENS):
        reasons.append("inside synced folder")
    if _looks_like_unc(raw) or _looks_like_unc(str(resolved)):
        reasons.append("network share")
    # A6.1 (ISS-KEYRINGFLOOD-9.13.0-001): repo root lives under the OS temp
    # dir AND the candidate data dir resolves under the real, persistent
    # default Cortex root (<os-data-root>/dzp-cortex/...) -- the EXACT
    # measured flood mechanism (5,353 dirs / 41.4 GB): every distinct
    # tmp_path-repo hashes to a NEW, never-reclaimed segment under a real,
    # permanent location. Deliberately scoped to this combination, not to
    # "repo under temp" alone (empirically measured: an unscoped repo-root-
    # only check false-positives on the ~1,100 existing tests across
    # tests/brain and tests/cortex_ui that safely pass an EXPLICIT
    # config['data_dir'] pointed at their OWN tmp_path scratch space --
    # never the real OS root, never the flood mechanism -- see
    # tests/cortex_ui/test_api_backup.py's `_cfg()` helper for the
    # ubiquitous safe pattern this refinement leaves untouched). A caller
    # using an explicit override that happens to coincide with the real
    # default root is still correctly caught, since this checks the
    # RESOLVED path, not which data_dir() branch produced it. Deliberately
    # NOT a redirect (Megumi plan-review ruling (a) -- a redirected
    # per-process temp data root would silently never persist across
    # process restarts for a real user whose project genuinely lives under
    # a temp-like path, a worse and harder-to-diagnose failure than a loud,
    # actionable rejection).
    if _is_relative_to(resolved, (_os_data_root() / "dzp-cortex").resolve()) and any(
        _is_relative_to(repo, temp_root) for temp_root in _temp_dir_roots()
    ):
        reasons.append("repo root under the OS temp dir")

    if reasons:
        if not allow_unsafe:
            # BUG-CORTEX-002 (v9.3.0): surface the fix, not just the rejection.
            # The common trigger is a project living under OneDrive/Dropbox/etc.,
            # where the only valid persistent location is an absolute OS data dir.
            hint = (
                "Cortex data must live OUTSIDE the repo and OUTSIDE synced/network "
                "folders. Fix: set DZP_CORTEX_DATA_DIR (or 'data_dir:' in "
                "brain.config.yaml) to an absolute OS path, e.g. "
                "%LOCALAPPDATA%\\dzp-cortex\\<id> on Windows or "
                "~/.local/share/dzp-cortex/<id> on macOS/Linux. The built-in default "
                "(unset data_dir) already resolves there automatically. To share one "
                "brain across nested installs without an absolute machine path, set "
                "'install_group:' / DZP_CORTEX_INSTALL_GROUP instead (see brain/README.md)."
            )
            raise UnsafePathError(
                f"Unsafe Cortex data_dir rejected: {resolved} ({', '.join(reasons)}).\n{hint}"
            )
        warnings.warn(f"Unsafe Cortex data_dir allowed by explicit override: {resolved} ({', '.join(reasons)})")


_MIRROR_ROOT_DIRNAME = "dzp-cortex-backups"

# AMD10-55 batch 2 (G4, ISS-LIVEDATADIRDELETE-9.13.0-001): single-invocation,
# always-printed break-glass for `_assert_not_vanished()` below. See
# CortexDataDirVanishedError's own docstring and CLAUDE.md's DZP_ALLOW_*
# override registry (Sukuna ceremony row pending for this entry).
_REINIT_OVERRIDE_ENV = "DZP_ALLOW_CORTEX_REINIT"
_REINIT_OVERRIDE_VALUE = "1"
# Name of the install-ledger file, for refusal messages only (the authoritative
# constant is `install_ledger.LEDGER_FILENAME`; this module imports that module
# lazily, so the literal is repeated here and pinned equal by a test).
_LEDGER_FILENAME_FOR_MESSAGES = "installs.json"

# SEC-DATADIRGUARD-9.13.0-P1-002 (fixed in this batch): a throwaway-marked
# directory whose ledger record shows sustained use spanning at least this
# many seconds is treated as evidence of a real, long-lived install --
# regardless of what its G1 marker claims -- overriding an ambient
# DZP_CORTEX_THROWAWAY=1 left set at the moment of creation. A genuine
# short-lived e2e throwaway install (created and torn down within one test
# run, seconds to low minutes) never reaches this threshold.
LEDGER_SUSTAINED_USE_THRESHOLD_SECONDS = 24 * 60 * 60


def _resolve_keeping_deleted_leaf(d: Path) -> Path:
    """`d.resolve()`, except for a leaf another process is deleting right now.

    On Windows an existing directory that is mid-delete (delete-pending: a
    handle is still open on it) resolves to a name under the volume's
    `$Extend/$Deleted` area, not to its own path. A `data_dir()` open racing a
    purge then received that scratch path as the data directory, and its
    lock, existence check, marker write and returned path were all wrong
    (`ISS-INSTALLLOCKRACE-9.13.0-001`, seen under load). When the resolved
    path has moved into `$Extend` although the given path did not, the leaf
    keeps its own name under its resolved parent -- the path it will have once
    the delete finishes and the purge's own lock path is built from. Every
    other path resolves exactly as before."""
    resolved = d.resolve()
    if "$Extend" in resolved.parts and "$Extend" not in d.parts:
        return d.parent.resolve() / d.name
    return resolved


def resolve_data_dir(
    repo_root: str | Path, config: dict | None = None, *, allow_unsafe: bool = False
) -> Path:
    """AMD10-55 batch 2 (G4, Revision 3 R3-2): NON-CREATING resolver --
    computes the exact same path `data_dir()` would resolve to, using the
    identical override/default logic (including `validate_data_dir()`'s
    safety checks), but performs NO filesystem write of any kind: no
    directory creation, no marker write, no ledger write. `data_dir()` below
    calls this function first and then does its own creation-side-effects,
    so every caller that needs to KNOW a data dir's path without risking
    creating it (the vanished-install tripwire, `backup_mirror_root()`'s own
    own-data-dir containment check) can do so safely.
    """
    config = config or {}
    override = str(config.get("data_dir") or "").strip()
    if override:
        d = Path(override).expanduser()
        # A4: anchor relative overrides to repo_root (paths.py:75).
        # Without this, a relative path resolves against CWD which changes
        # depending on how/where the CLI is invoked, producing different
        # data directories for the same repo.
        if not d.is_absolute():
            d = Path(repo_root).resolve() / d
    else:
        # BUG-CORTEX-001 (v9.3.0): use the resolved install segment, which honors
        # an `install_group` shared label (env/config) before falling back to the
        # per-repo hash. This is the portable, no-absolute-path shared-brain path.
        d = _os_data_root() / "dzp-cortex" / resolve_install_segment(repo_root, config)

    validate_data_dir(d, repo_root, allow_unsafe=allow_unsafe)
    resolved = _resolve_keeping_deleted_leaf(d)
    if not override:
        # AMD10-55 batch 2 remediation round 4 (ISS-TESTLIVEROOTDIR-9.13.0-001):
        # see _guard_pytest_unisolated_default_root()'s own docstring -- this
        # is a DIFFERENT check from resolve_install_segment()'s own
        # _guard_pytest_unisolated() above (segment-hint presence vs.
        # root-safety), deliberately both required.
        _guard_pytest_unisolated_default_root(resolved, config)
    return resolved


def backup_mirror_root(repo_root: str | Path, config: dict | None = None) -> Path:
    """AMD10-55 batch 2 (G3, spec section "G3 -- Off-directory backup mirror").

    Off-directory sibling root Cortex mirrors backups/salt/control.db/
    memories into, and where the G4 mirror ledger (Revision 3 R3-1) lives.
    Deliberately named distinctly from `cortex.control.mirror` (the UNRELATED
    control.db->Cortex preference outbox, v9.13.0 UI-08) to avoid confusing
    the two features -- see this row's implementation record.

    Configurable via `DZP_CORTEX_MIRROR_DIR` (env, checked first) or
    `config['backup']['mirror_dir']`; default `<os-data-root>/dzp-cortex-backups`,
    a SIBLING of `per_user_cortex_root()`.

    Revision 3 R3-3 (binding): the RESOLVED-real-path mirror must be
    strictly OUTSIDE `per_user_cortex_root()` and outside this invocation's
    own resolved data directory -- refused (`UnsafePathError`) at config
    load, never silently relocated. DISCLOSED SCOPE LIMIT: this cannot
    enumerate every OTHER repo's custom, non-default `data_dir` override
    system-wide (not a knowable, enumerable set from a single process) --
    it covers every DEFAULT-located data dir (the per_user_cortex_root()
    check) and this invocation's own data dir (whether default or a custom
    override), which is the same class of scope limit G2's batch-1
    own-default check already carries and discloses.
    """
    config = config or {}
    backup_cfg = config.get("backup") or {}
    override = str(
        os.environ.get("DZP_CORTEX_MIRROR_DIR") or backup_cfg.get("mirror_dir") or ""
    ).strip()
    if override:
        d = Path(override).expanduser()
        if not d.is_absolute():
            d = Path(repo_root).resolve() / d
    else:
        # AMD10-55 batch 2 remediation round 1 (ISS-LIVEDATADIRDELETE-9.13.0-001):
        # the DEFAULT (non-override) branch below is exactly the leak Gojo's
        # 2026-09-23 measurement caught -- see _guard_pytest_unisolated_mirror()'s
        # own docstring / PytestMirrorDirIsolationError's docstring for why this
        # check exists and why it must NOT reuse has_isolation_signal().
        _guard_pytest_unisolated_mirror(config)
        d = _os_data_root() / _MIRROR_ROOT_DIRNAME
    resolved = d.resolve()
    _validate_mirror_root(resolved, repo_root, config)
    return resolved


def resolve_mirror_install_dir(
    repo_root: "str | Path", config: "dict | None", data_dir_path: "str | Path"
) -> Path:
    """AMD10-55 batch 3 (`SEC-DATADIRGUARD-9.13.0-P3-007`, Megumi
    re-review NEWID-F): the ONE shared computation of a per-install mirror
    subdirectory -- `backup_mirror_root(repo_root, config) / Path(data_dir_path).name`
    -- previously duplicated independently in THREE places (`brain.py`'s
    `_resolve_mirror_dir_best_effort()`, `_recover_cmd()`'s `--from-mirror`
    default branch, and `cortex.health.build_status()`'s mirror-health
    wiring). Three independent copies of the SAME join is exactly the
    divergence risk that produced `SEC-DATADIRGUARD-9.13.0-P1-006`
    (remediation round 3's own NEWID-A): one copy appended the segment,
    another did not, and the documented default `brain recover
    --from-mirror` usage silently looked in the wrong directory. A future
    change to the per-install scoping scheme (sanitization, a different
    join character, a nested layout) now touches exactly ONE function.

    Never raises for the caller's convenience beyond what `backup_mirror_root()`
    itself raises (`UnsafePathError` on an R3-3 containment violation,
    `PytestMirrorDirIsolationError` under an unisolated pytest run) -- callers
    that need a fail-soft `None` on any resolution failure (matching the
    existing `_resolve_mirror_dir_best_effort()`/`build_status()` call-site
    posture) wrap this in their own `try`/`except`, exactly as they already
    did for the inline computation this replaces."""
    return backup_mirror_root(repo_root, config) / Path(data_dir_path).name


def _guard_pytest_unisolated_mirror(config: dict) -> None:
    """AMD10-55 batch 2 remediation round 1 (`ISS-LIVEDATADIRDELETE-9.13.0-001`):
    fail closed, with a distinctly named exception (mirroring
    `_guard_pytest_unisolated()`'s own reasoning for `PytestDataDirIsolationError`),
    when a pytest run is active and `backup_mirror_root()`'s caller has given it
    no explicit MIRROR isolation.

    Deliberately does NOT reuse `has_isolation_signal()` (`DZP_CORTEX_DATA_DIR`/
    `DZP_CORTEX_INSTALL_GROUP`/config `data_dir`/`install_group`): that signal is
    unconditionally present under this codebase's own `tests/conftest.py`
    autouse fixture, so it would never actually fire here -- see
    `PytestMirrorDirIsolationError`'s own docstring for the measured leak this
    would otherwise leave open. Checked here (not via a shared helper) because
    the discriminating signal is deliberately DIFFERENT from the data-dir one.

    Near-zero legitimate cost in-suite: `tests/conftest.py`'s
    `_dzp_cortex_ephemeral_mirror_dir` autouse fixture pins
    `DZP_CORTEX_MIRROR_DIR` before any test body runs, so this guard is
    exempted for every normal in-suite test before it could ever fire; it
    exists as defense-in-depth for a caller that reaches `backup_mirror_root()`
    without going through that fixture. A dedicated low-level test of the raw
    default-branch computation bypasses this via `monkeypatch.setattr()` on
    this function directly (test-only, never a production escape hatch)."""
    if "pytest" not in sys.modules:
        return
    if os.environ.get("DZP_CORTEX_MIRROR_DIR"):
        return
    backup_cfg = (config or {}).get("backup") or {}
    if str(backup_cfg.get("mirror_dir") or "").strip():
        return
    raise PytestMirrorDirIsolationError(
        "cortex.paths.backup_mirror_root() was called (default, non-override "
        "branch) while a pytest run is active, with no DZP_CORTEX_MIRROR_DIR "
        "env override and no explicit config['backup']['mirror_dir']. This is "
        "the exact condition that let a real test (tests/brain/"
        "test_ui01g_extraction.py's restore test, 2026-09-23) write 6 real "
        "backup files into the LIVE %LOCALAPPDATA%/dzp-cortex-backups/ root "
        "(ISS-LIVEDATADIRDELETE-9.13.0-001 remediation round 1). Fix: ensure "
        "this call goes through the tests/conftest.py autouse fixture that "
        "pins DZP_CORTEX_MIRROR_DIR to a tmp_path_factory root, or pass an "
        "explicit config['backup']['mirror_dir'] for a test that intentionally "
        "exercises the mirror mechanism."
    )


def _validate_mirror_root(resolved: Path, repo_root: "str | Path", config: dict) -> None:
    per_user_root = per_user_cortex_root()
    if resolved == per_user_root or _is_relative_to(resolved, per_user_root):
        raise UnsafePathError(
            f"Cortex backup mirror_dir {resolved} resolves inside the per-user Cortex "
            f"root ({per_user_root}) -- refusing (Revision 3 R3-3: the mirror must be "
            "strictly outside the data it protects)"
        )
    try:
        own_data_dir = resolve_data_dir(repo_root, config)
    except Exception:
        own_data_dir = None
    if own_data_dir is not None and (
        resolved == own_data_dir or _is_relative_to(resolved, own_data_dir)
    ):
        raise UnsafePathError(
            f"Cortex backup mirror_dir {resolved} resolves inside this invocation's "
            f"own data directory ({own_data_dir}) -- refusing (Revision 3 R3-3)"
        )


# ---------------------------------------------------------------------------
# AMD10-147 Step 6 (ISS-CAPACITYLEASE-9.13.0-001): the HOST CAPACITY LEASE root.
#
# `<os-data-root>/dzp-cortex-host`, a SIBLING of `dzp-cortex` and `dzp-cortex-backups`, one tree per OS user. It is
# outside `per_user_cortex_root()` (so `brain purge-data-dir`, whose containment test is component-wise, can never
# reach it; "dzp-cortex-host" shares a string prefix with "dzp-cortex", not a path component), outside every install's
# data directory (so `brain repair-perms` never lists it) and recorded in no ledger and no install marker. The
# resolver is PURE: it creates nothing, reads no ledger and no marker. `DZP_CORTEX_LEASE_DIR` (absolute path) overrides
# it; the override is validated like the default and is reported by `lease_root_overridden()` so a grant can say so.
# ---------------------------------------------------------------------------
_LEASE_ROOT_DIRNAME = "dzp-cortex-host"
LEASE_DIR_ENV = "DZP_CORTEX_LEASE_DIR"


def default_host_lease_root() -> Path:
    """The DEFAULT lease root (`<os-data-root>/dzp-cortex-host`), ignoring any override. Pure; the harness delete
    guard protects it whatever the environment says."""
    return (_os_data_root() / _LEASE_ROOT_DIRNAME).resolve()


def lease_root_overridden() -> bool:
    """True when `DZP_CORTEX_LEASE_DIR` is in effect (a grant then carries `LEASE_ROOT_OVERRIDDEN`)."""
    return bool(os.environ.get(LEASE_DIR_ENV, "").strip())


def _guard_pytest_unisolated_lease() -> None:
    """Fail closed (a distinct exception, see `PytestLeaseIsolationError`) when a pytest run reaches the DEFAULT lease
    root with no `DZP_CORTEX_LEASE_DIR` isolation. Near-zero cost in-suite: `tests/conftest.py` pins the variable for
    every test, so this is defense in depth."""
    if "pytest" not in sys.modules:
        return
    if os.environ.get(LEASE_DIR_ENV, "").strip():
        return
    raise PytestLeaseIsolationError(
        "cortex.paths.host_lease_root() was called while a pytest run is active, with no DZP_CORTEX_LEASE_DIR "
        "override. An unisolated call would take a REAL host capacity lease in the live per-user root. Fix: ensure "
        "this call goes through the tests/conftest.py autouse fixture that pins DZP_CORTEX_LEASE_DIR to a "
        "tmp_path_factory root, or pass an explicit root."
    )


def _lease_protected_roots(repo_root, config) -> "list[tuple[str, Path]]":
    """What the lease root must never equal, sit inside, or contain: the per-user Cortex root, the backup mirror
    root (every way it can be configured), this invocation's own data directory and the repository root."""
    protected: "list[tuple[str, Path]]" = [("the per-user Cortex root", per_user_cortex_root())]
    mirror_candidates: "list[Path]" = [(_os_data_root() / _MIRROR_ROOT_DIRNAME)]
    for raw in (os.environ.get("DZP_CORTEX_MIRROR_DIR"), ((config or {}).get("backup") or {}).get("mirror_dir")):
        raw = str(raw or "").strip()
        if not raw:
            continue
        m = Path(raw).expanduser()
        if not m.is_absolute():
            if repo_root is None:
                continue
            m = Path(repo_root).resolve() / m
        mirror_candidates.append(m)
    for m in mirror_candidates:
        protected.append(("the backup mirror root", m.resolve()))
    if repo_root is not None:
        try:
            protected.append(("this invocation's own data directory", resolve_data_dir(repo_root, config or {})))
        except Exception:  # noqa: BLE001 - an unresolvable data dir cannot be compared; the other roots still are
            pass
        protected.append(("the repository root", Path(repo_root).resolve()))
    return protected


def _validate_lease_root(resolved: Path, repo_root, config) -> None:
    for label, root in _lease_protected_roots(repo_root, config):
        if resolved == root or _is_relative_to(resolved, root) or _is_relative_to(root, resolved):
            raise UnsafePathError(
                f"the host capacity lease root {resolved} equals, contains or sits inside {label} ({root}) "
                "-- refusing (the lease must live outside every Cortex data location)"
            )


#: Windows reparse tags a lease root may NOT pass through: symbolic links and mount points (junctions).
#: Other reparse tags (cloud-sync placeholders, Dev Drive, redirection filters) do not move the real location
#: the way these two do and are accepted; a reparse point whose tag cannot be read is refused (fail closed).
_IO_REPARSE_TAG_SYMLINK = 0xA000000C
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


def _link_component_of(d: Path, skip: int = 0) -> "Path | None":
    """The first component of the ORIGINAL (unresolved) absolute path `d` that is a symlink, junction (mount point)
    or an unreadable-tag reparse point, else None. The first `skip` components (the drive/anchor counts as one) are
    TRUSTED and not inspected -- used for the default root, whose OS data root is the OS's own. Read-only
    (`os.lstat`, never follows); a missing component ends the walk (nothing below it can be a link). A `..` part is
    refused whatever `skip` is: it would make the lexical walk differ from the path the OS opens
    (SEC-LEASEROOTLINKRESOLVE-9.13.0-P2-001)."""
    import stat as _stat

    if any(part == ".." for part in d.parts):
        return d
    current = Path(d.anchor) if d.anchor else Path()
    for index, part in enumerate(d.parts[1:] if d.anchor else d.parts, start=1 if d.anchor else 0):
        current = current / part
        if index < skip:
            continue
        try:
            st = os.lstat(current)
        except OSError:
            return None
        if _stat.S_ISLNK(st.st_mode):
            return current
        if os.name == "nt" and getattr(st, "st_file_attributes", 0) & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
            tag = getattr(st, "st_reparse_tag", 0)
            if tag in (_IO_REPARSE_TAG_SYMLINK, _IO_REPARSE_TAG_MOUNT_POINT) or not tag:
                return current
    return None


def host_lease_root(config: "dict | None" = None, *, repo_root: "str | Path | None" = None) -> Path:
    """The host capacity lease root. PURE: creates nothing, reads no ledger, no marker, no `installs.json`.

    `DZP_CORTEX_LEASE_DIR` (checked first; must be an absolute path) else `<os-data-root>/dzp-cortex-host`. Under
    pytest with neither, `PytestLeaseIsolationError`. Every component of the ORIGINAL path (for the default root: only
    the lease leaf below the OS data root) must be a real directory (no symlink or junction/mount point; checked before `resolve()`, `UnsafePathError`). The RESOLVED path must not equal, sit inside, or contain the
    per-user Cortex root, the backup mirror root, this invocation's own data directory or the repository root
    (`UnsafePathError`). `repo_root`/`config` are optional: a caller without a repository (the UI service) gets the
    checks that need none."""
    override = os.environ.get(LEASE_DIR_ENV, "").strip()
    trusted = 0  # an operator-named override is inspected in full
    if override:
        d = Path(override).expanduser()
        if not d.is_absolute():
            raise UnsafePathError(f"{LEASE_DIR_ENV} must be an absolute path")
    else:
        _guard_pytest_unisolated_lease()
        _data_root = _os_data_root()
        d = _data_root / _LEASE_ROOT_DIRNAME
        trusted = len(_data_root.parts)  # the OS data root is the OS's own; only the lease leaf is inspected
    # Link check on the ORIGINAL path BEFORE resolve(): resolve() would hide a linked root (or parent) behind its
    # target, which every later link check would then see as an ordinary directory (SEC-LEASEROOTLINKRESOLVE-9.13.0-P2-001).
    if _link_component_of(d, trusted) is not None:
        raise UnsafePathError(
            "the host capacity lease root path passes through a symbolic link, junction or reparse point -- refusing "
            "(configure the real directory, not a link to it)"
        )
    resolved = d.resolve()
    _validate_lease_root(resolved, repo_root, config)
    return resolved


#: The 16-byte magic every PLAINTEXT SQLite database starts with, and the size of the
#: database header it begins (AMD10-121, `SEC-ENROLLLEDGER-9.13.0-P3-016`).
_SQLITE_MAGIC = b"SQLite format 3\x00"
_SQLITE_HEADER_BYTES = 100
#: Every SQLite / SQLCipher page size is a power of two >= 512, and the file is a whole
#: number of pages, so a complete encrypted database is always a multiple of 512 bytes.
_SQLITE_MIN_PAGE_BYTES = 512


def _has_brain_db(d: Path) -> bool:
    """True iff `d/brain.db` is a regular file that PLAUSIBLY holds a database.

    AMD10-121 (`SEC-ENROLLLEDGER-9.13.0-P3-016`): this used to be `is_file()` alone,
    so a zero-byte or garbage file named `brain.db` disarmed the vanished-install
    tripwire (its "present, so nothing vanished" early return) and, on the write
    side, recorded `has_data=True` for a database that held nothing. The rule is a
    cheap header/size check -- it never opens the database (the hot path runs on
    every `data_dir()` call and an encrypted store cannot be opened without its key):

    * plaintext: the file begins with the 16-byte SQLite magic and is at least the
      100-byte header long; or
    * encrypted (SQLCipher has no plaintext header): a non-empty file whose size is a
      multiple of 512.

    Over-block analysis: `sqlite3.connect()` leaves a ZERO-BYTE `brain.db` until the
    first write, which is not yet data -- it is deliberately NOT accepted, so a fresh
    install opened in that window records `has_data=False` and a later loss of the
    empty directory is still an ordinary first run. A real database always carries
    the magic (written at its first commit; the store does not use WAL, whose main
    file would otherwise stay empty) or, encrypted, whole pages. The only legitimate
    file this rejects is a torn write that left a partial page; with `has_data`
    already recorded that refuses with the break-glass available, which is the safe
    direction. Residual, disclosed: 512*n bytes of junk still passes -- confirming a
    database is real needs a key and an open, which this check deliberately does not
    do. Never raises."""
    p = d / "brain.db"
    confirmed_file = False
    try:
        if not p.is_file():
            return False
        confirmed_file = True
        size = p.stat().st_size
        if size <= 0:
            return False
        if size >= _SQLITE_HEADER_BYTES:
            with p.open("rb") as fh:
                if fh.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC:
                    return True
        return size % _SQLITE_MIN_PAGE_BYTES == 0
    except OSError:
        # AMD10-121 round 2 (`SEC-ENROLLLEDGER-9.13.0-P3-020`): once the path has been
        # confirmed to be a regular file, an I/O error while sizing or reading it (an
        # antivirus or backup filter, a sharing violation, a permission change) means
        # "cannot prove it is NOT a database", not "absent". The tripwire exists to stop
        # silently creating an empty install over a real one, and a present-but-locked
        # file is evidence the install exists, so it counts as present: the safe
        # direction for the tripwire. (A zero-byte file never reaches a read.)
        return confirmed_file


# AMD10-55 batch 2 remediation round 2 (ISS-LEDGERVANISHFRESH-9.13.0-001):
# dedicated isolation env for the PRIMARY per-user install ledger, mirroring
# DZP_CORTEX_MIRROR_DIR's own reasoning one level up the same family -- see
# _guard_pytest_unisolated_primary_ledger()'s docstring for why neither the
# pre-existing DZP_CORTEX_DATA_DIR nor DZP_CORTEX_MIRROR_DIR signal covers
# this path.
_PRIMARY_LEDGER_ISOLATION_ENV = "DZP_CORTEX_PRIMARY_LEDGER_DIR"


def _guard_pytest_unisolated_primary_ledger(config: dict) -> None:
    """AMD10-55 batch 2 remediation round 2 (`ISS-LEDGERVANISHFRESH-9.13.0-001`):
    fail closed, with a distinctly named exception (mirroring
    `_guard_pytest_unisolated_mirror()`'s own reasoning), when a pytest run is
    active and `_primary_ledger_root()`'s caller has given it no explicit
    PRIMARY-LEDGER isolation.

    Deliberately does NOT reuse `has_isolation_signal()` (would never fire,
    same reasoning as the mirror guard) NOR `DZP_CORTEX_MIRROR_DIR` (a
    DIFFERENT location, protecting a different root) -- the discriminating
    signal here is `DZP_CORTEX_PRIMARY_LEDGER_DIR` alone.

    Near-zero legitimate cost in-suite: `tests/conftest.py`'s
    `_dzp_cortex_ephemeral_primary_ledger_dir` autouse fixture pins this env
    var before any test body runs, so this guard is exempted for every normal
    in-suite test before it could ever fire; it exists as defense-in-depth for
    a caller that reaches `_primary_ledger_root()` without going through that
    fixture."""
    if "pytest" not in sys.modules:
        return
    if os.environ.get(_PRIMARY_LEDGER_ISOLATION_ENV):
        return
    raise PytestPrimaryLedgerIsolationError(
        "cortex.paths._primary_ledger_root() was called while a pytest run is "
        "active, with no DZP_CORTEX_PRIMARY_LEDGER_DIR env override. This is "
        "the exact condition that let this remediation's OWN first RED test "
        "run write four real segments (ledgerfresh-a/b/sticky/vanish) into "
        "the LIVE %LOCALAPPDATA%/dzp-cortex/installs.json root "
        "(ISS-LEDGERVANISHFRESH-9.13.0-001, measured 2026-09-23). Fix: ensure "
        "this call goes through the tests/conftest.py autouse fixture that "
        "pins DZP_CORTEX_PRIMARY_LEDGER_DIR to a tmp_path_factory root, or "
        "pass an explicit override for a test that intentionally exercises "
        "the real per-user ledger location."
    )


def _primary_ledger_root(config: "dict | None" = None) -> Path:
    """AMD10-55 batch 2 remediation round 2 (`ISS-LEDGERVANISHFRESH-9.13.0-001`):
    the PRIMARY per-user install ledger's root -- `per_user_cortex_root()` in
    production, an isolated override under pytest. Deliberately a SEPARATE
    function from `per_user_cortex_root()` itself: that function is the real
    containment BOUNDARY other callers (G2's delete guard, G3's mirror
    containment check) must keep resolving to the true machine-wide root
    regardless of test context -- only the ledger read/write call sites in
    this module route through this indirection.
    """
    override = os.environ.get(_PRIMARY_LEDGER_ISOLATION_ENV)
    if override:
        return Path(override).resolve()
    _guard_pytest_unisolated_primary_ledger(config or {})
    return per_user_cortex_root()


def _primary_ledger_root_or_refuse(config: "dict | None", *, resolved: "Path | None" = None) -> Path:
    """`SEC-ENROLLLEDGER-9.13.0-P3-029` (tripwire-side sibling of `-P3-026`): resolve the
    primary ledger root for a fail-closed decision, converting a root that cannot be resolved
    into `CortexDataDirVanishedError` with a remedy instead of letting a raw exception escape.

    FAILS CLOSED: with no primary ledger to consult it cannot be proven that the install never
    held data, so it refuses. `DZP_ALLOW_CORTEX_REINIT` deliberately does NOT apply -- the
    override bypasses the *evidence* of a ledger (a record or an unreadable file), and there is
    nothing to bypass here; the fix is to make the location resolvable. The distinctly named
    pytest isolation guard (`PytestPrimaryLedgerIsolationError`) is re-raised unchanged: it
    reports a test-harness defect and converting it would hide it."""
    try:
        return _primary_ledger_root(config)
    except PytestPrimaryLedgerIsolationError:
        raise
    except Exception as exc:
        where = f" for {resolved}" if resolved is not None else ""
        raise CortexDataDirVanishedError(
            f"The per-user Cortex install-ledger root cannot be resolved{where} ({exc!r}), so it "
            "cannot be proven that this install never held data. Refusing to proceed "
            "(fail closed); nothing was created or modified.\n"
            "Make the per-user Cortex data location resolvable -- on Windows set LOCALAPPDATA, "
            "elsewhere set XDG_DATA_HOME or make the home directory resolvable -- then retry. "
            f"{_REINIT_OVERRIDE_ENV}=1 does not apply here: there is no ledger evidence to "
            "bypass. (SEC-ENROLLLEDGER-9.13.0-P3-029)"
        ) from exc


def _ledger_segment_record(root: "str | Path", segment: str) -> "tuple[str, dict | None]":
    """ONE read of the install ledger at `root`, classified and narrowed to
    `segment` (AMD10-119, `SEC-ENROLLLEDGER-9.13.0-P3-007`): returns
    `(state, record)` where `state` is `"absent"` | `"corrupt"` | `"ok"` (see
    `install_ledger.inspect_ledger()`) and `record` is this segment's record (always
    an object) only when `state == "ok"`, else `None`. A fail-closed decision reads
    a ledger through this and never through the tolerant `read_ledger()`, so a
    corrupt ledger can never be mistaken for an absent one."""
    from . import install_ledger as _install_ledger

    state, data = _install_ledger.inspect_ledger(root)
    if state != "ok":
        return state, None
    return state, data["installs"].get(segment)


def _assert_not_vanished(resolved: Path, repo_root: "str | Path", config: dict) -> None:
    """AMD10-55 batch 2 (G4, Revision 3 R3-1/R3-2): raise
    `CortexDataDirVanishedError` when either install ledger (primary or
    off-directory mirror) records that this install previously held data,
    but `resolved` is now missing or present without a `brain.db`. MUST be
    called strictly BEFORE any directory-creation side effect -- see
    `data_dir()`'s call site.

    Scope decision (disclosed): this tripwire (and `data_dir()`'s matching
    ledger-recording step) applies ONLY to the DEFAULT resolution branch (no
    explicit `config['data_dir']` override) -- identically to how
    `resolve_install_segment()`'s own pytest-isolation guard is already
    scoped ("... rather than in data_dir()'s explicit-override branch, which
    never reaches this function at all"). An explicit override is a
    caller-controlled, arbitrary location; unconditionally resolving
    `per_user_cortex_root()`/`backup_mirror_root()` for it would read/write
    the REAL machine-wide ledger file for every one of this codebase's many
    tests that use an explicit tmp_path `data_dir` override (the established,
    dominant test-isolation pattern here) -- a real isolation regression this
    scope decision avoids. `data_dir()` itself enforces this scoping by only
    calling this function (and the ledger-recording step) from its default
    branch.

    Gating field (remediation round 2, `ISS-LEDGERVANISHFRESH-9.13.0-001`):
    this tripwire fires on a ledger record's `has_data` flag, NOT on mere
    record presence. A record that exists but was never confirmed to hold
    data (the ordinary create-then-reopen-before-first-write sequence of a
    genuinely fresh install) is indistinguishable from no record at all --
    see `install_ledger.record_open()`'s own docstring for the full
    root-cause explanation and `install_ledger`'s module docstring for the
    `has_data` field contract.

    FAILS CLOSED on an unreadable ledger (AMD10-119,
    `SEC-ENROLLLEDGER-9.13.0-P3-007`, USER ruling 2026-09-30): when `resolved` is
    missing (or has no `brain.db`) and EITHER ledger file exists but is corrupt or
    malformed, this refuses too -- the same `CortexDataDirVanishedError`, the same
    posture as owner enrollment (AMD10-105) -- because it cannot prove the install
    never held data. Neither ledger overrides the other: positive evidence
    (`has_data`) in any readable ledger refuses as "previously held data";
    otherwise an unreadable ledger in either location refuses, since a readable
    sibling with no record cannot vouch for the unreadable one (the G3 mirror
    exists so that losing ONE ledger does not disarm this check). A healthy
    install (`brain.db` present) returns above and is never affected, and a
    genuinely fresh machine with NO ledger file at all is unchanged. The
    unreadable file is never modified. `DZP_ALLOW_CORTEX_REINIT=1` still bypasses
    the two ledger-evidence refusals, loudly.

    It does NOT bypass the third refusal: when the per-user ledger ROOT cannot be
    resolved at all (`_primary_ledger_root_or_refuse`, `SEC-ENROLLLEDGER-9.13.0-P3-029`)
    there is no ledger evidence to bypass, so that raise comes before the override is
    consulted and the remedy is to make the location resolvable
    (`SEC-ENROLLLEDGER-9.13.0-P3-031`).
    """
    if resolved.exists() and _has_brain_db(resolved):
        return

    segment = resolved.name
    per_user_root = _primary_ledger_root_or_refuse(config, resolved=resolved)
    per_state, per_rec = _ledger_segment_record(per_user_root, segment)

    mirror_root = None
    mirror_state, mirror_rec = "absent", None
    try:
        mirror_root = backup_mirror_root(repo_root, config)
        mirror_state, mirror_rec = _ledger_segment_record(mirror_root, segment)
    except Exception as _mirror_exc:
        # Remediation round 3 (Megumi NEWID-B / SEC-DATADIRGUARD-9.13.0-P2-003):
        # `install_ledger.get_record()` itself never raises (best-effort,
        # typed-None-return by design -- see its own docstring), so the only
        # thing this catch can ever observe is `backup_mirror_root()` raising
        # -- always a genuine problem (an R3-3 containment misconfiguration,
        # a pytest-isolation guard, or an unexpected OS error), NEVER a
        # legitimate "mirror not configured yet" state (this function has no
        # such state -- absent explicit config it always resolves a default
        # path). Silently swallowing this let the tripwire's mirror half be
        # skipped with zero signal, which can let the "surviving mirror
        # ledger BLOCKS initialization" guarantee (spec Revision 3 R3-1)
        # degrade to primary-ledger-only evaluation without anyone knowing
        # the mirror was never actually consulted.
        #
        # Disposition (loud, not fail-closed-block): failing this whole
        # tripwire closed on ANY mirror-resolution error would mean an
        # unrelated backup.mirror_dir misconfiguration blocks EVERY
        # data_dir() open for the affected install, a blast radius far wider
        # than the narrow disaster-recovery gap this closes -- the primary
        # per-user ledger (resolved above, before this `try`, through
        # `_primary_ledger_root_or_refuse`, which fails closed) continues to
        # provide its own independent protection regardless. R3-1's "BLOCKS,
        # never merely warns" text governs what happens once a SURVIVING
        # MIRROR RECORD is found, not what happens when the mirror cannot be
        # read at all -- so making the failure LOUD (matching NEWID-C's
        # mirror_backup() disposition, for consistency across the G3/G4
        # mirror subsystem) closes the silence Megumi identified without
        # introducing a new, disproportionate blocking failure mode.
        mirror_root = None
        mirror_state, mirror_rec = "absent", None
        print(
            f"WARNING (SEC-DATADIRGUARD-9.13.0-P2-003): could not verify the "
            f"G3 backup-mirror install ledger for segment {resolved.name!r} "
            f"while checking whether {resolved} is a genuine first run or a "
            f"vanished install -- {_mirror_exc!r}. Proceeding using ONLY the "
            "primary per-user ledger for this check; if your backup.mirror_dir "
            "is misconfigured or unreadable, the G3 mirror is NOT currently "
            "providing its half of this protection. Run `brain status` / fix "
            "your mirror configuration.",
            file=sys.stderr,
        )

    per_has_data = bool(per_rec and per_rec.get("has_data"))
    mirror_has_data = bool(mirror_rec and mirror_rec.get("has_data"))
    unreadable_files = [
        str(Path(root) / _LEDGER_FILENAME_FOR_MESSAGES)
        for root, state in ((per_user_root, per_state), (mirror_root, mirror_state))
        if state == "corrupt" and root is not None
    ]
    if not per_has_data and not mirror_has_data and not unreadable_files:
        # Genuine first run, OR a record exists but neither ledger has ever
        # confirmed it held data -- both are legal no-ops (ISS-LEDGERVANISHFRESH-9.13.0-001).
        return

    if os.environ.get(_REINIT_OVERRIDE_ENV) == _REINIT_OVERRIDE_VALUE:
        if per_has_data or mirror_has_data:
            why = (
                "a surviving install-ledger record showing this install previously held "
                "data"
            )
        else:
            why = (
                "an unreadable install ledger (installs.json) that cannot prove this "
                "install never held data -- the unreadable file is left untouched"
            )
        print(
            f"OVERRIDE: {_REINIT_OVERRIDE_ENV}=1 -- re-initialising {resolved} despite "
            f"{why} (single-invocation break-glass, AMD10-55 G4, "
            "ISS-LIVEDATADIRDELETE-9.13.0-001).",
            file=sys.stderr,
        )
        return

    repair = ""
    if unreadable_files:
        repair = (
            "The install ledger (installs.json) cannot be read (corrupt or malformed): "
            + ", ".join(unreadable_files)
            + ". It was NOT modified. Repair or remove that file, then retry. "
            "Removing it makes Cortex treat this as a brand-new install and silently "
            "create an empty one; if this install held data, restore it first "
            "(docs/guides/CORTEX_DATA_SAFETY.md section 6). "
            "(SEC-ENROLLLEDGER-9.13.0-P3-007)\n"
        )

    def _ledger_word(state: str, rec: "dict | None") -> str:
        if rec:
            return "present"
        return "unreadable" if state == "corrupt" else "absent"

    if per_has_data or mirror_has_data:
        raise CortexDataDirVanishedError(
            f"Cortex data directory {resolved} is missing or has no usable brain.db (absent, empty or not a database), but the "
            f"install ledger (segment={segment!r}) records it as previously holding data "
            f"(primary_ledger={_ledger_word(per_state, per_rec)}, "
            f"mirror_ledger={_ledger_word(mirror_state, mirror_rec)}). Refusing to silently "
            "re-create an empty install over what may be a lost one.\n"
            + repair
            + "Recovery: `brain recover --from-mirror` (if a backup mirror exists), or the "
            f"single-invocation break-glass {_REINIT_OVERRIDE_ENV}=1 if this "
            "re-initialisation is deliberate."
        )
    raise CortexDataDirVanishedError(
        f"Cortex data directory {resolved} is missing or has no usable brain.db (absent, empty or not a database), and the install "
        f"ledger cannot be read (primary_ledger={_ledger_word(per_state, per_rec)}, "
        f"mirror_ledger={_ledger_word(mirror_state, mirror_rec)}), so it cannot be proven "
        f"that this install (segment={segment!r}) never held data. Refusing to create a "
        "fresh empty install over what may be a lost one.\n"
        + repair
        + "Other recovery: `brain recover --from-mirror` (only if the whole data directory "
        "was lost and a backup mirror exists), or the single-invocation break-glass "
        f"{_REINIT_OVERRIDE_ENV}=1 if this re-initialisation is deliberate."
    )


def _owner_ledger_roots(repo_root: "str | Path", config: dict) -> "list[Path]":
    """The install-ledger roots AMD10-105 reads/writes for owner enrollment:
    the primary per-user ledger, plus the off-directory backup-mirror ledger --
    the SAME two locations `_assert_not_vanished()` reads (R3-1). A mirror that
    cannot be resolved (`backup_mirror_root()` raises on an R3-3 containment
    misconfiguration) is reported loudly on stderr and skipped, matching that
    function's own disposition (SEC-DATADIRGUARD-9.13.0-P2-003): one
    misconfigured `backup.mirror_dir` must not by itself block or silently
    disable this check -- the primary ledger keeps protecting regardless."""
    # `SEC-ENROLLLEDGER-9.13.0-P3-029`: an unresolvable primary root fails closed with the
    # vanished-install error; `owner_enrollment_ledger_verdict()` maps it to "unresolvable"
    # (`SEC-ENROLLLEDGER-9.13.0-P3-030`).
    roots = [_primary_ledger_root_or_refuse(config)]
    try:
        roots.append(backup_mirror_root(repo_root, config))
    except Exception as _mirror_exc:
        print(
            "WARNING (ISS-ENROLLAFTERDELETE-9.13.0-001): could not resolve the G3 "
            "backup-mirror install ledger while checking owner-enrollment history "
            f"-- {_mirror_exc!r}. Using ONLY the primary per-user ledger for this "
            "check; the mirror is NOT currently providing its half of this "
            "protection. Run `brain status` / fix your mirror configuration.",
            file=sys.stderr,
        )
    return roots


def owner_enrollment_ledger_verdict(repo_root: "str | Path", config: "dict | None" = None) -> str:
    """AMD10-105 (`ISS-ENROLLAFTERDELETE-9.13.0-001`): what do the install
    ledgers say about whether an owner was EVER enrolled for this install?

    Returns one of:

    * `"recorded"`   -- a readable ledger (primary or mirror) carries the
      sticky `owner_enrolled` flag for this install's segment. Positive
      evidence: a fresh, unauthenticated enrollment must be refused.
    * `"unreadable"` -- no readable ledger records enrollment, but a ledger
      FILE exists and cannot be read (corrupt / wrong shape). "Never enrolled"
      cannot be proven, so the caller must fail closed.
    * `"unresolvable"` -- the per-user ledger ROOT cannot be resolved at all
      (no `LOCALAPPDATA` / `XDG_DATA_HOME` / resolvable home), so no ledger can be
      consulted and no file is involved (`SEC-ENROLLLEDGER-9.13.0-P3-030`). Decided
      exactly like `"unreadable"` (fail closed); it is a separate value only so the
      caller can give the right remedy: make the location resolvable, never "repair
      or remove installs.json".
    * `"none"`       -- every ledger location is either absent or readable
      with no enrollment record for this segment: a genuinely fresh install.
    * `"untracked"`  -- this install resolves through an explicit
      `config['data_dir']` override, which the install ledger has never tracked
      (G4's disclosed scope decision, see `_assert_not_vanished()`); the caller
      applies no ledger opinion.

    Never creates a directory or writes a file. `"recorded"` wins over
    `"unreadable"` when both are present (positive evidence is not weakened by
    an unrelated unreadable sibling). Callers must treat `"unreadable"` and
    `"unresolvable"` identically for the decision.
    """
    config = config or {}
    if str(config.get("data_dir") or "").strip():
        return "untracked"
    segment = resolve_data_dir(repo_root, config).name
    from . import install_ledger as _install_ledger

    unreadable = False
    try:
        ledger_roots = _owner_ledger_roots(repo_root, config)
    except CortexDataDirVanishedError:
        # `SEC-ENROLLLEDGER-9.13.0-P3-029`: the primary ledger cannot be consulted at all, so
        # "never enrolled" cannot be proven -- fail closed. `SEC-ENROLLLEDGER-9.13.0-P3-030`: its
        # own verdict, because no file is involved and the remedy differs.
        return "unresolvable"
    for root in ledger_roots:
        # ONE read per root (AMD10-119, `SEC-ENROLLLEDGER-9.13.0-P3-007`): the
        # classification and the record come from the same read, so a later read
        # failure cannot turn a "recorded" root into "none".
        state, data = _install_ledger.inspect_ledger(root)
        if state == "corrupt":
            unreadable = True
        elif state == "ok" and _install_ledger.owner_enrolled_recorded(
            data["installs"].get(segment)
        ):
            return "recorded"
    return "unreadable" if unreadable else "none"


_WARNED_ONCE: "set[tuple]" = set()
_WARNED_ONCE_LOCK = threading.Lock()


def _first_time_warning(key: tuple) -> bool:
    """True the first time `key` is seen in this process (thread-safe). The
    owner-stamp warning is re-raised by the sign-in and service-start
    back-fills, so without this a permanently unwritable ledger would repeat it on
    every sign-in (`SEC-ENROLLLEDGER-9.13.0-P3-005`)."""
    with _WARNED_ONCE_LOCK:
        if key in _WARNED_ONCE:
            return False
        _WARNED_ONCE.add(key)
        return True


def record_owner_enrolled(repo_root: "str | Path", config: "dict | None" = None) -> None:
    """AMD10-105: stamp the sticky `owner_enrolled` flag into BOTH install
    ledgers for this install (default resolution branch only -- same scope as
    the G4 recording step in `data_dir()`).

    Best-effort by design and LOUD on failure: an owner must never be locked
    out of their own first enrollment because ledger bookkeeping failed, but a
    stamp that could not be written means the protection is NOT established, and
    that is said on stderr rather than swallowed. Never raises.

    PER-LEDGER and idempotent (AMD10-105 round 1, `SEC-ENROLLLEDGER-9.13.0-P3-002`):
    each ledger root is stamped on its own, and a root that already records the
    owner is left untouched (`install_ledger.mark_owner_enrolled()` returns
    without locking or writing). So calling this again -- from a successful
    sign-in or from service start -- heals a flag that was lost from ONE ledger
    while the other kept it, instead of treating "either has it" as "both are
    fine"."""
    try:
        config = config or {}
        if str(config.get("data_dir") or "").strip():
            return
        segment = resolve_data_dir(repo_root, config).name
        from . import install_ledger as _install_ledger

        failed = [
            str(root)
            for root in _owner_ledger_roots(repo_root, config)
            if not _install_ledger.mark_owner_enrolled(root, segment)
        ]
        if failed and _first_time_warning(("owner-stamp",) + tuple(failed)):
            print(
                "WARNING (ISS-ENROLLAFTERDELETE-9.13.0-001): could not record owner "
                "enrollment in the install ledger at: " + ", ".join(failed) + ". "
                "Deleting control.db will NOT be detected via that ledger until it is "
                "readable and writable again.",
                file=sys.stderr,
            )
    except Exception as exc:
        print(
            "WARNING (ISS-ENROLLAFTERDELETE-9.13.0-001): could not record owner "
            f"enrollment in the install ledger ({type(exc).__name__}); the "
            "enrollment itself was NOT affected.",
            file=sys.stderr,
        )


def _assert_repo_root_exists_for_new_install(resolved: Path, repo_root: "str | Path") -> None:
    """ISS-STRAYLIVEINSTALL-9.13.0-001 mechanical guard: raise
    `DataDirRepoRootMissingError` when `resolved` (the default-branch data
    directory) does not exist yet -- i.e. `data_dir()` is about to CREATE a new
    install -- and `repo_root` is not an existing directory. A plain script that
    passes a throwaway or nonexistent repo path otherwise creates a permanent
    live install, marker and two ledger records; the pytest-only guards do not
    apply outside pytest. Pure checks, no filesystem write. A pre-existing
    install (data directory present) returns untouched, regardless of whether
    its repo still exists."""
    if resolved.exists():
        return
    try:
        repo_ok = Path(repo_root).is_dir()
    except (OSError, ValueError):
        repo_ok = False
    if repo_ok:
        return
    raise DataDirRepoRootMissingError(
        f"Refusing to create a new Cortex install: the repo root {str(repo_root)!r} is not an "
        "existing directory (or cannot be read), and no install exists yet for it "
        f"(would have created {resolved}). Pass the real repo directory. To see where an "
        "install WOULD live without creating anything, use cortex.paths.resolve_data_dir(). "
        "(ISS-STRAYLIVEINSTALL-9.13.0-001)"
    )


def data_dir(repo_root: str | Path, config: dict | None = None, *, allow_unsafe: bool = False) -> Path:
    config = config or {}
    is_override = bool(str(config.get("data_dir") or "").strip())
    d = resolve_data_dir(repo_root, config, allow_unsafe=allow_unsafe)

    # AMD10-55 G4 (Revision 3 R3-2): the tripwire runs strictly BEFORE any
    # creation side effect below -- and, per _assert_not_vanished()'s own
    # docstring, only for the DEFAULT resolution branch (never an explicit
    # config['data_dir'] override).
    if not is_override:
        _assert_not_vanished(d, repo_root, config)
        # ISS-STRAYLIVEINSTALL-9.13.0-001: refuse to CREATE a new install for a
        # repo root that is not an existing directory. Same default-branch-only
        # scope and the same pre-write position as the tripwire above (an
        # explicit config['data_dir'] override is caller-controlled and never
        # reaches here); resolve_data_dir()/_assert_not_vanished() performed no
        # write, so a refusal leaves no directory, marker or ledger trace. An
        # install whose data directory already exists is left alone, so a repo
        # that was later moved or deleted does not lock its owner out.
        _assert_repo_root_exists_for_new_install(d, repo_root)

    # ISS-INSTALLLOCKRACE-9.13.0-001: everything that decides about, creates or
    # marks the directory runs under ONE lock, and that lock is a SIBLING file in
    # the parent directory (install_lock.sibling_lock_path), never a file inside
    # the directory. The previous order -- exists() and ensure_owner_only_dir()
    # first, the lock (a file INSIDE the directory) second -- let a purge that
    # held the lock delete the directory, lock file included, between the open's
    # existence check and its lock: the open then proceeded unlocked, wrote its
    # marker into a deleted directory and returned a path that no longer
    # existed. Placement relative to the guards above: the repo-root guard and
    # the G4 tripwire stay first and write-free, in their committed order, so a
    # refused call takes no lock and leaves no trace. Both are repeated inside
    # the lock, but ONLY when the directory is absent there (the one case that
    # is about to create it): a purge can remove an install between the
    # outer checks and the lock, and without the repeat that race would create
    # the install the guards exist to refuse. If the sibling lock cannot be
    # created (an unwritable parent, e.g. a configured data_dir override) the
    # legacy in-directory lock is used when the directory exists, and only if
    # that also fails does the call proceed UNLOCKED, each with install_lock's
    # one-time stderr line -- availability over strictness, the same posture
    # as the contention timeout.
    #
    # AMD10-55 G1 (ISS-LIVEDATADIRDELETE-9.13.0-001): `_existed_before` is
    # captured BEFORE this call's own creation side effect and now INSIDE the
    # lock, so ensure_marker() can tell "genuinely new" from "pre-existing,
    # needs backfill" -- see cortex.install_marker's module docstring for why
    # that distinction is the anti-spoofing core of the whole marker design.
    #
    # SEC-001 (CWE-732, Toji audit 2026-08-03, v9.12.0 Wave B2): owner-only
    # directory creation (POSIX 0700 / Windows icacls best-effort), replacing
    # the prior bare mkdir(parents=True, exist_ok=True) whose resulting mode
    # depended entirely on the process umask. See recovery.ensure_owner_only_dir's
    # docstring for the full primitive contract, including the existing-path
    # (pre-existing broader-mode directory) gap deferred to Wave B4.
    #
    # AMD10-55 batch 3 (SEC-DATADIRGUARD-9.13.0-P3-002): the same lock closes the
    # unlocked race where two processes racing to first-open this SAME new
    # directory could each independently compute a `kind` and the LAST writer
    # wins regardless of which decision was correct, and (SEC-DATADIRGUARD-
    # 9.13.0-P3-003) is the lock cortex.recover.safe_remove_data_dir() holds, so
    # a creator and a deleter of the same directory can never interleave. See
    # cortex.install_lock's own docstring.
    #
    # AMD10-55 G1: best-effort, never blocks ordinary data_dir() usage --
    # install_marker.ensure_marker() itself never raises (see its own
    # docstring), so no try/except is needed here.
    from . import install_lock as _install_lock
    from . import install_marker as _install_marker
    from . import recovery as _recovery
    with _install_lock.acquire_install_guard_lock(
        d,
        lock_file=_install_lock.sibling_lock_path(d),
        create_lock_parent=True,
    ):
        _existed_before = d.exists()
        if not _existed_before and not is_override:
            # Same order as the outer pair (tripwire, then repo-root guard) so
            # a call that both would refuse raises the same type in either place.
            _assert_not_vanished(d, repo_root, config)
            _assert_repo_root_exists_for_new_install(d, repo_root)
        _recovery.ensure_owner_only_dir(d)
        marker = _install_marker.ensure_marker(
            d, repo_root=repo_root, config=config, is_new_dir=not _existed_before,
        )

    # AMD10-55 G4: best-effort record of this open into BOTH ledgers (R3-1) --
    # scoped to the default branch only, matching _assert_not_vanished()'s own
    # scope decision above. Never blocks ordinary data_dir() usage.
    #
    # Remediation round 2 (ISS-LEDGERVANISHFRESH-9.13.0-001): `has_data` is
    # computed HERE, from the actual filesystem state at the moment of this
    # open, and threaded into record_open() -- this is the write-side half of
    # the has_data contract _assert_not_vanished() reads above. A fresh
    # install's first several data_dir() calls (before anything writes
    # brain.db) record has_data=False every time; the call that happens after
    # brain.db is first written flips it (stickily) to True.
    if not is_override:
        try:
            from . import install_ledger as _install_ledger
            segment = d.name
            has_data_now = _has_brain_db(d)
            per_user_root = _primary_ledger_root(config)
            _install_ledger.record_open(
                per_user_root, segment, declared_kind=(marker or {}).get("kind"),
                has_data=has_data_now,
            )
            try:
                mirror_root = backup_mirror_root(repo_root, config)
                _install_ledger.record_open(
                    mirror_root, segment, declared_kind=(marker or {}).get("kind"),
                    has_data=has_data_now,
                )
            except Exception:
                pass
        except Exception:
            pass
    return d


def db_path(repo_root: str | Path, config: dict | None = None, *, allow_unsafe: bool = False) -> Path:
    return data_dir(repo_root, config, allow_unsafe=allow_unsafe) / "brain.db"


def _path_exists(p: Path) -> bool:
    """`Path.exists()` that treats an OSError as "not there": on Python 3.12+ a directory that is delete-pending
    (a purge's `rmtree` has returned but a handle keeps it alive for a moment) raises PermissionError."""
    try:
        return p.exists()
    except OSError:
        return False


def _is_existing_dir(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def _install_root_of(path: "str | Path") -> "Path | None":
    """The install root `path` is, or lies under: a DIRECT child of the per-user Cortex root
    (`per_user_cortex_root()`), which is what `data_dir()` creates and marks and what `brain purge-data-dir`
    deletes. None when `path` is outside the per-user root (a test directory, an explicit `data_dir` override,
    which no purge ever deletes) or is the per-user root itself. Pure computation: creates nothing, never raises."""
    try:
        per_user = per_user_cortex_root()
        candidate = Path(os.path.abspath(str(path)))
        for p in (candidate, Path(os.path.realpath(str(candidate)))):
            if _is_relative_to(p, per_user):
                parts = p.relative_to(per_user).parts
                return per_user / parts[0] if parts else None
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def ensure_install_child_dir(path: "str | Path", make=None) -> None:
    """Create `path` (an install's data directory or a directory inside it) WITHOUT ever recreating an install
    root that has been purged (`ISS-INSTALLLOCKLATE-9.13.0-001`).

    Only `data_dir()` may create an install root: it holds the sibling install lock and writes the marker. The
    helpers that create things AFTER `data_dir()` returned (`Store.__init__`, `index_lock.acquire_index_lock`,
    `memories_dir`, `model_cache`, `control.store.control_dir`) used `makedirs(parents=True)` with no lock and no
    look at whether the install still exists, so a purge that deleted the install in between left a BARE
    directory with no marker, which `brain purge-data-dir` refuses ("marker-missing") and so can never remove.

    Behaviour: a path that already exists, or that is outside every install root (see `_install_root_of`), goes
    straight to `make` exactly as before (no lock, no cost). A path that must be CREATED under an install root
    takes the install root's sibling lock (so a purge cannot interleave), re-checks UNDER it that the root still
    exists, and only then calls `make`; a root that is gone raises `FileNotFoundError` and nothing is created
    (no marker means no later purge could clean it up, so refusing is the safe direction). A lock that cannot be
    taken proceeds after the same existence check (availability over strictness, the posture `data_dir()` itself
    takes); the window that leaves is a purge landing between that check and `make`, the disclosed bounded
    residual in `docs/guides/CORTEX_DATA_SAFETY.md`.

    `make` defaults to `recovery.ensure_owner_only_dir` (owner-only creation); `acquire_index_lock` passes a plain
    `mkdir(parents=True, exist_ok=True)` to keep its mode."""
    from . import recovery as _recovery

    make = make or _recovery.ensure_owner_only_dir
    p = Path(path)
    if _path_exists(p):
        make(p)
        return
    root = _install_root_of(p)
    if root is None:
        make(p)
        return

    def _refuse() -> "None":
        import errno

        raise FileNotFoundError(
            errno.ENOENT,
            "the Cortex install directory no longer exists (it was removed); refusing to recreate it without its "
            "install marker, which only paths.data_dir() writes (ISS-INSTALLLOCKLATE-9.13.0-001)",
            str(root),
        )

    if not _is_existing_dir(root):
        _refuse()
    from . import install_lock as _install_lock

    with _install_lock.acquire_install_guard_lock(
        root,
        lock_file=_install_lock.sibling_lock_path(root),
        create_lock_parent=True,
    ):
        if not _is_existing_dir(root):
            _refuse()
        make(p)


def memories_dir(repo_root: str | Path, config: dict | None = None, *, allow_unsafe: bool = False) -> Path:
    d = data_dir(repo_root, config, allow_unsafe=allow_unsafe) / "memories"
    ensure_install_child_dir(d)
    return d


def model_cache(repo_root: str | Path, config: dict | None = None, *, allow_unsafe: bool = False) -> Path:
    d = data_dir(repo_root, config, allow_unsafe=allow_unsafe) / "model-cache"
    ensure_install_child_dir(d)
    return d


def index_log(repo_root: str | Path, config: dict | None = None, *, allow_unsafe: bool = False) -> Path:
    return data_dir(repo_root, config, allow_unsafe=allow_unsafe) / "index.log"
