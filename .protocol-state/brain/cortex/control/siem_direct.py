"""Tier-2 DIRECT-WRITE SIEM emission helper for in-process Cortex operations.

v9.13.0 UI-75 (Phase 2.6 SIEM track), engineering plan row UI-75:
"Direct-write cortex_crypto/cortex_index/cortex_recovery emission (Tier 2,
in-process, no staging-file hop) -- key operations, encryption state
changes, decrypt failures, index/recovery job outcomes."

Governing documents:
  - `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
    §4.2 ("Cortex-domain-triggered events (crypto, most of system) write
    here directly -- Cortex code already has control.db access, so there
    is no need to round-trip through the staging file for these"), §5.1
    (source_component table: cortex_crypto/cortex_index/cortex_recovery
    are all "2 (direct)"), §5.4 (the fail-soft contract, binding).
  - `cortex/control/audit.py` (UI-10) -- the authoritative, structurally
    closed `siem_events` writer this module forwards through, UNMODIFIED.
  - `cortex/control/telemetry_ingest.py` (UI-79) -- the sibling Tier-1-to-
    Tier-2 BRIDGE that established the "open control.db via
    cortex.control.store.connect(), call audit.record_event(), resolve
    install_id via cortex.paths.install_id()" pattern this module reuses
    directly for a Tier-2 IN-PROCESS caller instead of a staging file.

WHY THIS IS A SEPARATE MODULE FROM `scripts/siem_emit.py` (the Tier-1
shim): `siem_emit.py` is dependency-free BY DESIGN -- it must run inside a
short-lived git-hook subprocess that cannot assume a Cortex data
directory/control.db is reachable, configured, or fast to open (see that
module's own D1 "enum-mirror disclosure" docstring section). Every caller
of THIS module, by contrast, is already deep inside Cortex's own
in-process call graph (crypto/index/recovery operations orchestrated by
brain.py's CLI wrappers) with full `cortex.*` import access -- there is no
dependency-free constraint to honor here, and round-tripping through a
staging file would only add latency and a second failure surface for
events that can be written directly, exactly as SIEM design §4.2
prescribes.

COMPUTE/RENDER PLACEMENT (binding for this task): this module is called
ONLY from the CLI-wrapper/orchestration layer (`brain.py`'s `_key_cmd`/
`_encrypt_cmd`/`_recover_cmd`/`_index`), never from inside a pure compute
function in `cortex/crypto.py`, `cortex/recover.py`, or `cortex/ingest.py`.
Those modules' UI-01e/f security-sensitive-tranche docstrings establish a
"zero CLI/I-O coupling" invariant for their own functions (mechanically
asserted by `tests/brain/test_ui01e_extraction.py`'s
`_assert_zero_cli_coupling`); adding a `siem_direct.emit_direct()` call
inside any of them would be a NEW I/O side effect smuggled into what those
modules' own tests guarantee is pure compute. This module exists precisely
so the orchestration layer has an injectable seam to call INSTEAD.

FAIL-SOFT CONTRACT (SIEM design §5.4), binding, mirrors `siem_emit.emit()`
verbatim for this module's own boundary:
  1. No timeout is separately implemented here -- `store.connect()` already
     sets `PRAGMA busy_timeout = 10000` (10s) on every connection it opens,
     which is the existing, already-tolerated I/O budget every other
     control.db writer in this codebase (`owner_identity.py`, `profile.py`,
     `disclosure.py`, `telemetry_ingest.py`) already accepts -- inventing a
     SEPARATE, shorter budget for this one caller would be new,
     undisclosed behavior, not a fail-soft improvement.
  2. `emit_direct()` NEVER raises, under any failure mode (control.db
     unreachable/locked/corrupt, disk full, permission denied, a malformed
     field). Every failure is caught by the single outer `except Exception`
     boundary and the function returns `False`.
  3. This module never acquires, creates, or waits on
     `.protocol-state/.state.lock` or any lock outside `control.db`'s own
     SQLite-internal locking -- inherited automatically, since the only I/O
     primitive used is `cortex.control.store.connect()`, which itself never
     touches that path (RISK REGISTER ITEM 3, `store.py`'s own module
     docstring).
  4. Validation failure (`AuditValidationError` from `audit.record_event()`
     -- an out-of-catalogue `type`/`source_component`/`severity`, an
     oversized/malformed bounded-text field, an absolute `path_scope`) is
     caught by the same outer boundary and results in a silent drop
     (`False`), never a retry loop.
  5. Callers are expected to additionally wrap their OWN call site in a
     belt-and-suspenders `try/except` (the same double-guard shape UI-77's
     `_siem_emit_repair_host_integrity`/`_siem_emit_doctor_host_integrity`
     already established for the Tier-1 shim) -- this module's own internal
     guard is the PRIMARY contract, not a substitute for that discipline.
"""
from __future__ import annotations

import sqlite3

from . import audit as _audit
from . import store as _control_store
from .. import paths as _paths


def emit_direct(
    repo_root,
    cfg: "dict | None",
    *,
    event_class: str,
    type: str,
    severity: str,
    source_component: str,
    outcome: "str | None" = None,
    error_detail_code: "str | None" = None,
    override_reason: "str | None" = None,
    path_scope: "str | None" = None,
    session_id: "str | None" = None,
    correlation_id: "str | None" = None,
    issue_id: "str | None" = None,
    allow_unsafe: bool = False,
) -> bool:
    """Write one `siem_events` row directly against `control.db` (Tier-2,
    no staging-file hop).

    `install_id` is resolved internally via `cortex.paths.install_id()` --
    the SAME algorithm `scripts/siem_emit.py::_local_install_id()`
    independently mirrors for its own Tier-1 callers (UI-72's D2), so a
    Tier-1 event and a Tier-2 direct-write event for the same repo always
    carry the identical `install_id`. Callers of this module never resolve
    or pass `install_id` themselves.

    Returns `True` on a confirmed write, `False` on ANY failure --
    including an unreachable/locked `control.db`, a closed-enum/bounded-
    text validation failure, or an unresolvable `install_id`. NEVER raises
    (SIEM design §5.4 items 2+4; see module docstring).
    """
    conn: "sqlite3.Connection | None" = None
    try:
        install_id = _paths.install_id(repo_root)
        conn = _control_store.connect(repo_root, cfg, allow_unsafe=allow_unsafe)
        _audit.record_event(
            conn,
            event_class=event_class,
            type=type,
            severity=severity,
            source_component=source_component,
            install_id=install_id,
            session_id=session_id,
            correlation_id=correlation_id,
            issue_id=issue_id,
            outcome=outcome,
            error_detail_code=error_detail_code,
            override_reason=override_reason,
            path_scope=path_scope,
        )
        return True
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
