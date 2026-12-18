"""Facade: Encryption domain (governing Sec10 row: key status, set, export,
recover; encrypt check, execute, rollback, and gated purge).

Classification (function-level, documented judgment):
- key status / export preflight / migration planning: `read`.
- key set: `destructive` (SEC-CORTEXUI-9.13.0-001, 2026-08-11 Megumi
  Phase-1 checkpoint). `cortex.crypto.key_set`/`store_passphrase` has zero
  guard against overwriting an in-use key -- no `key_status` pre-check, no
  confirmation, no distinction between a first-ever set and an overwrite
  of a key a live encrypted DB already depends on. If encryption is
  already enabled, calling this with a different passphrase silently
  replaces the derivable key; the existing encrypted DB becomes unreadable
  except by the old passphrase, which the system tracks nowhere. This is
  not hypothetical: it is exactly the failure mode the project's own
  2026-08-10 live-keyring-clobber incident hit in production (via test
  contamination, not even a real caller). `mutate` under-classified this
  because "ordinarily reversible" is only true if the operator
  independently remembers the old passphrase -- the system provides no
  safety net. Reclassified to `destructive` per Megumi's accepted minimal
  option (a): a uniform stricter class, over-classifying the safe
  first-time-setup case as friction rather than leaving the overwrite case
  under-guarded as danger. Megumi's option (b) -- splitting into a
  `key_status`-checked "initial set" path (read-gated) plus a stricter
  "rotate/overwrite" path, mirroring the `indexing.run_index`/
  `run_index_dry_run` precedent -- is the more precise design and is
  deliberately NOT done here; it is Phase-3 follow-up work.
- key export (raw or wrapped) and key recover: `break_glass` -- Sec6.3
  names "key ... or equivalent authority" in that class verbatim.
- The encrypt migration itself (check/execute/rollback/purge) is exposed
  here only as a PLAN (the argv the CLI-layer migration entry point runs):
  the facade never spawns processes (Sec5.1); actual execution belongs to
  the Phase-3 job manager (plan Sec2 Phase 3), which will carry the
  destructive/break_glass gating for execute/purge at that point.

Wired directly to the UI-01e-extracted `cortex.crypto` functions.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cortex import crypto as _crypto

from cortex_ui.service.errors import CortexUIError, ErrorCode

from . import capability


@dataclass(frozen=True)
class KeyStatusRequest:
    data_dir: Path
    cfg: dict


@dataclass(frozen=True)
class KeyStatusResult:
    status: dict


@capability("read")
def get_key_status(request: KeyStatusRequest) -> KeyStatusResult:
    """Key/keyring status -- cortex.crypto.key_status."""
    return KeyStatusResult(status=_crypto.key_status(request.data_dir, request.cfg))


@dataclass(frozen=True)
class KeySetRequest:
    data_dir: Path
    passphrase: str
    account: str = "default"
    overwrite_confirmed: bool = False


@dataclass(frozen=True)
class KeySetResult:
    ok: bool


@capability("destructive")
def set_key(request: KeySetRequest) -> KeySetResult:
    """Store the passphrase in the OS keyring -- cortex.crypto.key_set.

    Classified `destructive`, not `mutate` (SEC-CORTEXUI-9.13.0-001):
    overwriting an in-use key is unrecoverable without the old passphrase,
    which the system tracks nowhere -- see module docstring for the full
    rationale and the 2026-08-10 live-keyring-clobber incident this
    reclassification answers.

    STRUCTURAL OVERWRITE GATE (AMD10-7, SEC-CORTEXUI-9.13.0-001 closure,
    2026-09-01): the `destructive` classification above only changes what
    the HTTP route requires -- `cortex_ui/service/api/encryption.py`'s
    `_set_key` handler calls `authz.py`'s full four-gate `authorize()`
    model (fresh password, step-up, typed consequence, backup ack) before
    ever reaching this function, and that route was already read+approved
    end-to-end by Megumi's 2026-08-18 T3.6-T3.9 Tier-3 review. But the
    facade function ITSELF, prior to this fix, had zero guard of its own:
    any direct caller of `set_key()` -- a future CLI surface, a test, or
    any other code that imports this function directly, bypassing the HTTP
    route and its `authorize()` gate entirely -- could silently clobber an
    already-cached OS-keyring entry with a second call, no confirmation
    required. That is the EXACT mechanism the 2026-08-10 live-keyring-
    clobber incident hit (via test contamination, not even a real caller).
    "Destructive" was therefore advisory at the facade layer: a label read
    by one specific caller (the route), not something the function
    enforced about itself.

    This fixes that by mirroring this codebase's own established
    precedent for a facade-owned guard on a `destructive`/`break_glass`
    operation -- `reset.py::factory_reset`'s `acknowledged: bool = False`
    field, and `reset.py`'s own `check_unrecoverable_ack`/
    `check_reset_confirmation` "fail loudly on an unacknowledged
    destructive request rather than silently no-op'ing" rule. Before
    writing, this function checks whether `request.account` ALREADY has a
    cached key in the OS keyring (`_crypto._keyring_get`, a read-only
    check -- the same primitive the route-level fresh-password chain does
    not touch and does not replace). If one exists and
    `request.overwrite_confirmed` is not exactly `True`, this raises
    `CortexUIError(ErrorCode.VALIDATION_FAILED)` and returns WITHOUT
    calling `_crypto.key_set` -- the existing key is left byte-for-byte
    untouched. `CortexUIError` is the correct raise per the Sec11.2/UI-04
    "no untyped exception past the facade boundary" contract
    (`tests/cortex_ui/test_error_taxonomy.py`), matching `factory_reset`'s
    own precedent exactly.

    A first-ever key set (no existing keyring entry for that account) is
    completely unaffected and proceeds exactly as before this fix -- this
    preserves the currently-@approved first-time-setup flow byte-for-byte;
    only the previously-100%-unguarded OVERWRITE path gains a new,
    structural refusal. `tests/cortex_ui/test_facade_encryption.py` proves
    this on the VALUE (the stored keyring material is asserted unchanged
    after a refused overwrite, not merely that some error was raised).

    DISCLOSED SCOPE BOUNDARY: `overwrite_confirmed` is deliberately NOT
    wired through `cortex_ui/service/api/encryption.py`'s route in this
    task (AMD10-7's file scope is this facade module + its own tests
    only) -- the route's `_set_key` handler still constructs
    `KeySetRequest(data_dir=..., passphrase=...)` without it, so an
    authenticated, fully four-gated rotate-via-HTTP request against an
    ALREADY-keyed account will now surface this refusal (mapped to a
    `CortexUIError` by the route's existing generic exception handler)
    rather than silently succeeding. Closing the previously-fully-
    unguarded direct-facade-call path takes priority over pre-wiring a new
    route-level confirmation UI, which is real, separate follow-up work --
    the SAME "Phase-3 follow-up work" scope this module's docstring
    already flagged for Megumi's deferred option (b) design (a
    `key_status`-checked "initial set" path plus a stricter "rotate/
    overwrite" path). See `.protocol-state/dev-notes.md` AMD10-7 entry.
    """
    if request.overwrite_confirmed is not True and _crypto._keyring_get(request.account) is not None:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=(
                "encryption key already set for this account -- overwriting an "
                "in-use key is unrecoverable without the old passphrase "
                "(SEC-CORTEXUI-9.13.0-001); pass overwrite_confirmed=True only "
                "after explicit caller-side confirmation"
            ),
        )
    _crypto.key_set(request.data_dir, request.passphrase, account=request.account)
    return KeySetResult(ok=True)


@dataclass(frozen=True)
class KeyExportPreflightRequest:
    repo: Path
    data_dir: Path
    out_path: Path


@dataclass(frozen=True)
class KeyExportPreflightResult:
    report: dict


@capability("read")
def preflight_key_export(request: KeyExportPreflightRequest) -> KeyExportPreflightResult:
    """Pre-export checks (no key material leaves) -- cortex.crypto.key_export_preflight."""
    return KeyExportPreflightResult(
        report=_crypto.key_export_preflight(
            request.repo, request.data_dir, request.out_path
        )
    )


@dataclass(frozen=True)
class KeyExportRawRequest:
    out_path: Path
    key: bytes
    confirm_text: str


@dataclass(frozen=True)
class KeyExportResult:
    written: bool


@capability("break_glass")
def export_key_raw(request: KeyExportRawRequest) -> KeyExportResult:
    """Write the RAW key to disk (confirmation-gated) --
    cortex.crypto.key_export_write_raw."""
    return KeyExportResult(
        written=_crypto.key_export_write_raw(
            request.out_path, request.key, confirm_text=request.confirm_text
        )
    )


@dataclass(frozen=True)
class KeyExportWrappedRequest:
    out_path: Path
    key: bytes
    passphrase: str
    install_id: str
    key_generation: str


@capability("break_glass")
def export_key_wrapped(request: KeyExportWrappedRequest) -> KeyExportResult:
    """Write the passphrase-wrapped key blob -- cortex.crypto.key_export_write_wrapped."""
    _crypto.key_export_write_wrapped(
        request.out_path,
        request.key,
        passphrase=request.passphrase,
        install_id=request.install_id,
        key_generation=request.key_generation,
    )
    return KeyExportResult(written=True)


@dataclass(frozen=True)
class KeyRecoverRequest:
    data_dir: Path
    blob: bytes
    passphrase: str
    force_foreign: bool = False
    validate_schema: bool = True


@dataclass(frozen=True)
class KeyRecoverResult:
    report: dict


@capability("break_glass")
def recover_key(request: KeyRecoverRequest) -> KeyRecoverResult:
    """Recover a key from a wrapped blob -- cortex.crypto.key_recover."""
    return KeyRecoverResult(
        report=_crypto.key_recover(
            request.data_dir,
            blob=request.blob,
            passphrase=request.passphrase,
            force_foreign=request.force_foreign,
            validate_schema=request.validate_schema,
        )
    )


@dataclass(frozen=True)
class EncryptMigrationPlanRequest:
    data_dir: Path
    check: bool = False
    rollback: bool = False
    execute: bool = False
    key_bytes: "bytes | None" = None
    purge_backup: bool = False


@dataclass(frozen=True)
class EncryptMigrationPlanResult:
    argv: list[str]


@capability("read")
def plan_encrypt_migration(request: EncryptMigrationPlanRequest) -> EncryptMigrationPlanResult:
    """Build (never run) the encrypt-migration argv --
    cortex.crypto.build_encrypt_migration_argv. Planning is observation;
    execution is a Phase-3 job-manager concern with its own gating."""
    return EncryptMigrationPlanResult(
        argv=_crypto.build_encrypt_migration_argv(
            request.data_dir,
            check=request.check,
            rollback=request.rollback,
            execute=request.execute,
            key_bytes=request.key_bytes,
            purge_backup=request.purge_backup,
        )
    )
