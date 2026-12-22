"""Facade: Forget domain (AMD14-2, USER rulings D122/D123/D124) -- destructive,
single-source Cortex content removal with a persistent tombstone
(`forgotten_sources`, schema v8) that survives re-index until explicitly
un-forgotten. See Todo's design record,
.protocol-state/pending-appends/2026-09-09-todo-AMD14-2-design.md, for the
full rationale this module implements. All logic lives in
`cortex.store.Store` (`forget_source`/`un_forget_source`/`forgotten_sources`/
`count_refs_for_source`); this module holds only typed request/result
dataclasses and thin wrappers, mirroring `cortex_ui/facade/research.py`'s
`delete_comparison`/`delete_study_artifact` thin-wrapper convention.

Classification (function-level, per Megumi's AMD14 plan-review Condition 1,
`SEC-CORTEXUI-9.13.0-P1-003`):

- `preview_forget_source`: `read` -- a count/existence check only, no
  mutation. MUST be a SEPARATE, lower-privilege capability from the
  destructive delete itself: `authz.py`'s four-gate model for
  `destructive`-class calls requires password + terminal step-up + typed
  consequence confirmation + backup acknowledgement BEFORE the call can
  succeed, but the confirmation ceremony's own UI needs the REAL chunk
  count displayed to the owner BEFORE those gates are satisfied -- there is
  no way to give the frontend that number through the destructive call
  itself (design record §5a).
- `forget_source`: `destructive` -- deletes content with significant
  recovery cost; a real, current backup is required (Gate 4). UPDATED
  (ISS-BACKUPFRESHRACE-9.13.0-001 T2, v9.13.0 A18-4): unlike every OTHER
  destructive route in this codebase, Gate 4 here is wired NOT to the
  shared, passive `app.state.backup_status_checker`, but to a
  Forget-specific closure (`cortex_ui.service.api.forget.
  _forget_backup_status_checker`) that CREATES a fresh backup inline when
  the existing one is stale, so Forget never dead-ends on `BACKUP_REQUIRED`
  with no in-app remedy (Todo's design record §3, Variant B; Megumi's
  ISS-BACKUPFRESHRACE plan-review §1.1, M-cond 9). This is a Forget-only
  UX layer per the USER's own scoping -- restore/reset/encryption
  continue to share the SAME passive checker instance unchanged. See
  `cortex_ui/service/api/forget.py`'s own module docstring for the full
  gate-flow writeup and `Store.forget_source()`'s own
  `expected_content_generation` docstring for the in-transaction
  race-close this inline backup composes with.
- `un_forget_source`: `mutate` -- removes a tombstone only, destroys
  nothing recoverable; only restores the pre-Forget discovery default
  (design record §4).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Type-documentation import only (facade functions take a caller-constructed,
# caller-owned `store: Any` -- DI, matching `cortex_ui.facade.reset.
# ResetSelfRequest.store`'s own precedent, see below). This import also
# satisfies cortex_ui.facade's own module-level "a wired module must show a
# direct cortex.* domain import" contract (tests/cortex_ui/
# test_facade_contract.py::test_wired_module_imports_cortex_domain_modules_directly)
# -- every method this module's functions call (forget_source/
# un_forget_source/forgotten_sources/count_refs_for_source) is a Store
# INSTANCE method, so there is no separate cortex.forget module-level
# function to import from the way research.py imports `cortex.research`.
#
# SEC-CORTEXFORGETSCOPE-9.13.0-P1-001 (Megumi's design ruling C.4):
# `_SCOPED_PREFIX_RE`/`_display_source`/`_scoped_storage_key` are the
# canonical scope-prefix pattern and its two-way transform, owned by
# `cortex.store` (CODE-001 precedent -- one definition, not duplicated).
# `_scoped_storage_key` is the inverse-of-`_display_source` helper this
# ruling calls for; it is a PURE function, never a `Store` method, so
# `Store` itself stays scope-agnostic per the ruling.
from cortex.store import (  # noqa: F401
    Store,
    _display_source,
    _scoped_storage_key,
    _SCOPED_PREFIX_RE,
)

from cortex_ui.service.errors import CortexUIError, ErrorCode

from . import capability


def _validate_source_path(source_path: str) -> str:
    """Rejects malformed/traversal-shaped `source_path`. `source_path` is a
    STRING KEY into `content_refs`/`forgotten_sources` -- it is never used
    to open a file directly anywhere in this call path, so a `..` segment
    cannot escape a directory here. This check is defense-in-depth against
    malformed input reaching the SQL layer, not traversal-exploit
    prevention (design record §5a).

    SEC-CORTEXFORGETSCOPE-9.13.0-P1-001 (Megumi's design ruling C.6, test
    shape point 5): a `source_path` that already carries an install-scope
    prefix (`_SCOPED_PREFIX_RE`, "@<12-hex>/...") is REJECTED outright, for
    EVERY scope including this active install's own -- the facade's
    `source_path` contract is always the DISPLAY form a query result or the
    frontend hands back (per `_display_source()`'s own established
    boundary; confirmed by direct code read that the frontend has no code
    path anywhere that could construct or possess a raw scoped storage
    key). Rejecting ALL scoped-looking input, rather than special-casing
    "unless it matches the caller's own active scope", is a deliberately
    STRICTER closure of the same cross-install-tombstone-visibility concern
    C.1 raised: it makes a foreign install's raw scoped key impossible to
    smuggle in as an alternate `source_path`, and it never needs to trust
    the caller's own claimed `scope` value against the string it was
    handed. Legitimate re-scoping happens exactly once, inside THIS module,
    via `_scoped_storage_key()`, driven by the caller-supplied `scope`
    field alone -- never by re-interpreting caller-supplied path text."""
    if not isinstance(source_path, str) or not source_path:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="source_path is required")
    if ".." in source_path:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="source_path must not contain '..' segments"
        )
    if _SCOPED_PREFIX_RE.match(source_path):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=(
                "source_path must be a display-form (unscoped) path; a raw "
                "install-scoped storage key is never a valid input here"
            ),
        )
    return source_path


@dataclass(frozen=True)
class PreviewForgetSourceRequest:
    """`store` is caller-constructed and caller-owned (DI, matching
    `cortex_ui.facade.reset.ResetSelfRequest.store`'s own precedent) -- this
    facade module never constructs a `Store` itself.

    `scope` (SEC-CORTEXFORGETSCOPE-9.13.0-P1-001, added post-launch): the
    caller's already-resolved `paths.index_scope(repo, cfg)` value -- a bare
    12-hex install_id for an install that has opted into a shared/scoped
    store, or `""` (the default) for an unscoped install. This module never
    resolves scope itself (it has no `repo`/`cfg`); an omitted `scope`
    preserves the exact pre-existing unscoped behavior."""

    store: Any  # cortex.store.Store
    source_path: str
    scope: str = ""


@dataclass(frozen=True)
class PreviewForgetSourceResult:
    source_path: str
    chunk_count: int  # content_refs rows that WOULD be removed
    already_tombstoned: bool


@capability("read")
def preview_forget_source(request: PreviewForgetSourceRequest) -> PreviewForgetSourceResult:
    """Real, pre-delete `chunk_count` for the Forget confirmation ceremony's
    UI -- see module docstring for why this MUST be a separate, read-class
    capability from `forget_source` itself. `chunk_count` uses the exact
    same `storage_key` WHERE clause `forget_source`'s own delete uses (via
    `Store.count_refs_for_source`), so the two can only disagree under a
    genuine concurrent write (disclosed race, not a security defect --
    design record §5a). An unknown/never-indexed `source_path` returns
    `chunk_count=0` rather than an error -- "already fully gone" is a
    legitimate, idempotent state, not a 404.

    SEC-CORTEXFORGETSCOPE-9.13.0-P1-001: `request.source_path` is always the
    DISPLAY form (validated, never itself scoped-looking -- see
    `_validate_source_path`); it is re-scoped via `_scoped_storage_key()`
    before either `Store` lookup, so a scoped install's real, matching
    `content_refs`/`forgotten_sources` rows are actually found. The
    RETURNED `source_path` is always the caller's original display-form
    value, never the internal scoped key -- this preview result must never
    re-leak the install-scope prefix `_display_source()` already stripped
    from every query result upstream."""
    source_path = _validate_source_path(request.source_path)
    scoped_key = _scoped_storage_key(source_path, scope=request.scope)
    chunk_count = request.store.count_refs_for_source(scoped_key)
    already_tombstoned = scoped_key in request.store.forgotten_sources()
    return PreviewForgetSourceResult(
        source_path=source_path, chunk_count=chunk_count, already_tombstoned=already_tombstoned
    )


@dataclass(frozen=True)
class ForgetSourceRequest:
    store: Any  # cortex.store.Store
    source_path: str
    reason: "str | None" = None
    # ISS-BACKUPFRESHRACE-9.13.0-001 T2 (v9.13.0, A18-4): the content_generation
    # value the CALLER's just-taken-or-confirmed-current inline backup
    # reflects (see cortex_ui.service.api.forget._ensure_fresh_backup) --
    # threaded straight through to Store.forget_source()'s own
    # `expected_content_generation` param (M-cond 9's in-transaction
    # re-verify-and-retry close). `None` (the default) skips the check
    # entirely, matching Store.forget_source()'s own default.
    expected_content_generation: "int | None" = None
    # SEC-CORTEXFORGETSCOPE-9.13.0-P1-001: see PreviewForgetSourceRequest.scope
    # docstring -- same contract, same default.
    scope: str = ""
    expected_restore_epoch: "str | None" = None


@dataclass(frozen=True)
class ForgetSourceResult:
    source_path: str
    removed_refs: int
    content_purged: int
    tombstoned: bool


@capability("destructive")
def forget_source(request: ForgetSourceRequest) -> ForgetSourceResult:
    """Permanently removes `source_path`'s content (ref-count/dedup aware --
    content byte-identically shared with another still-indexed source is
    left intact) and writes a D124 tombstone, atomically. Thin wrapper only
    -- all logic lives in `Store.forget_source()` (design record §1),
    matching `research.py`'s `delete_comparison`/`delete_study_artifact`
    convention. Idempotent: forgetting an already-forgotten (or
    never-indexed) source is a safe no-op that still (re-)writes the
    tombstone.

    SEC-CORTEXFORGETSCOPE-9.13.0-P1-001: `request.source_path` (validated
    display form) is re-scoped via `_scoped_storage_key()` before reaching
    `Store.forget_source()`, so the delete and the D124 tombstone write are
    both keyed correctly on a scoped install -- previously BOTH matched
    zero rows and tombstoned the wrong (display-form) key, a complete,
    silent no-op that reported false success. `Store.forget_source()`'s own
    return dict echoes back whatever key it was CALLED with (by design, see
    its own docstring) -- that would be the internal SCOPED key here, so
    this wrapper explicitly overrides `source_path` in the result with the
    caller's original display-form value rather than splatting the raw
    report dict, to avoid re-leaking the install-scope prefix
    `_display_source()` already strips everywhere else."""
    source_path = _validate_source_path(request.source_path)
    scoped_key = _scoped_storage_key(source_path, scope=request.scope)
    report = request.store.forget_source(
        scoped_key,
        reason=request.reason,
        expected_content_generation=request.expected_content_generation,
        expected_restore_epoch=request.expected_restore_epoch,
    )
    return ForgetSourceResult(
        source_path=source_path,
        removed_refs=report["removed_refs"],
        content_purged=report["content_purged"],
        tombstoned=report["tombstoned"],
    )


@dataclass(frozen=True)
class UnForgetSourceRequest:
    store: Any  # cortex.store.Store
    source_path: str
    # SEC-CORTEXFORGETSCOPE-9.13.0-P1-001: see PreviewForgetSourceRequest.scope
    # docstring -- same contract, same default.
    scope: str = ""


@dataclass(frozen=True)
class UnForgetSourceResult:
    source_path: str
    was_tombstoned: bool  # True iff a tombstone row actually existed and was removed


@capability("mutate")
def un_forget_source(request: UnForgetSourceRequest) -> UnForgetSourceResult:
    """Removes a D124 tombstone -- restores the pre-Forget discovery
    default (the source becomes ELIGIBLE for re-discovery on the NEXT
    `brain index` run; no content is re-inserted directly by this call).
    `mutate`-class (design record §4): destroys nothing recoverable, only
    flips a protection flag back off. Idempotent: un-forgetting an
    already-not-forgotten source is a harmless no-op.

    SEC-CORTEXFORGETSCOPE-9.13.0-P1-001: `request.source_path` (validated
    display form) is re-scoped via `_scoped_storage_key()` before reaching
    `Store.un_forget_source()`, so a scoped install's un-forget clears the
    SAME key `forget_source()` actually wrote the tombstone under."""
    source_path = _validate_source_path(request.source_path)
    scoped_key = _scoped_storage_key(source_path, scope=request.scope)
    was = request.store.un_forget_source(scoped_key)
    return UnForgetSourceResult(source_path=source_path, was_tombstoned=was)


@dataclass(frozen=True)
class ForgottenSourcesRequest:
    """`scope` -- see `PreviewForgetSourceRequest.scope` docstring -- same
    contract, same default. Added alongside the SEC-CORTEXFORGETSCOPE-
    9.13.0-P1-001 fix to close a SECOND, related gap Megumi's review flagged
    (design ruling C.1's secondary finding / C.4 point 4): `Store.
    forgotten_sources()` itself returns the FULL tombstone table with no
    scope filtering at all -- on a genuinely shared multi-install database,
    that set includes every OTHER install's tombstoned sources too, in
    THEIR raw scoped-key form. No caller currently lists the full
    tombstone set for display (the only prior caller,
    `preview_forget_source`, only ever checks membership of one specific
    already-correctly-scoped key, which needs no filtering to be correct),
    but this facade function exists so a future listing UI/CLI surface has
    a scope-safe, display-form entry point to call rather than reaching
    `Store.forgotten_sources()` directly and leaking cross-install
    provenance."""

    store: Any  # cortex.store.Store
    scope: str = ""


@dataclass(frozen=True)
class ForgottenSourcesResult:
    source_paths: "frozenset[str]"  # DISPLAY-form, filtered to the active scope only


@capability("read")
def forgotten_sources(request: ForgottenSourcesRequest) -> ForgottenSourcesResult:
    """Scope-filtered, DISPLAY-form listing of every tombstoned source for
    the ACTIVE install only.

    `Store.forgotten_sources()` stays scope-agnostic (per the design
    ruling, `Store` methods never learn about scope) and returns the WHOLE
    table; this wrapper mirrors `graph.py::release_readiness()`'s own
    `stale_sources` install-scope `LIKE`-prefix filtering precedent
    (SEC-GRAPH-009: "install-scoped, no cross-install path disclosure"):
    keep only entries that belong to this active scope (their own
    `@<scope>/` prefix -- or, for a genuinely UNSCOPED install, entries
    carrying NO scope prefix at all, since an unscoped install's own rows
    are exactly the ones `_SCOPED_PREFIX_RE` does NOT match), then strip
    the prefix via `_display_source()` before returning, so a caller here
    never sees another install's namespace, whether that install is scoped
    or unscoped."""
    raw = request.store.forgotten_sources()
    scope = request.scope
    if scope:
        own_prefix = f"@{scope}/"
        owned = {key for key in raw if key.startswith(own_prefix)}
    else:
        owned = {key for key in raw if not _SCOPED_PREFIX_RE.match(key)}
    return ForgottenSourcesResult(source_paths=frozenset(_display_source(key) for key in owned))
