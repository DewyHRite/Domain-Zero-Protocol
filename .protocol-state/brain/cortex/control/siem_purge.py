"""`siem_events` ledger purge -- Sukuna condition C7's capability-class half
(the chain-reset-marker half shipped in UI-80, `audit_chain.py::
write_chain_reset_marker`).

v9.13.0 UI-88, engineering plan row UI-88 (size M, Tier 3): "'Purge the local
ledger' as a `break_glass` operation per governing §6.3's own definition (the
word 'purge' is explicit in that list) and the new governing §10 Telemetry
capability row: all four gates (fresh password, terminal step-up, typed
consequence confirmation, backup-status acknowledgement), routed through the
shared `UI-35` `DestructiveConfirmModal` -- no per-screen reimplementation.
On execution, writes the distinguishable 'chain reset' marker (UI-80's half
of C7) as the new hash-chain anchor point."

Governing documents:
  - `docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
    §6.3 (capability classes: "`break_glass`: key, restore, purge,
    factory-reset, or equivalent authority" -- the four gates: fresh
    password, terminal step-up code, typed consequence confirmation, current
    backup-status acknowledgement), §8.1 (SIEM export amendment: "Purging
    the local `siem_events` ledger is `break_glass` per §6.3's own
    definition... it carries all four gates, and writes a distinguishable
    chain reset marker as the new hash-chain anchor point so a legitimate,
    authorized purge is never visually indistinguishable in the dashboard
    from the tamper condition the chain exists to detect"), §10's Telemetry
    capability-table row (purge = `break_glass`, all four gates,
    chain-reset marker).
  - `audits/2026-08-10-sukuna-siem-export-amendment-review.md` AR-07
    (assigns purge's capability class, citing §6.3's own "purge" wording --
    this module's only genuinely ambiguous interpretive question, resolved
    below in "BREAK_GLASS INTERPRETATION"), AR-08 (no task built the
    operation -- `UI-88`, this module, is that build), condition **C7**.
  - `cortex/control/audit_chain.py` (UI-80) -- `write_chain_reset_marker()`,
    whose own docstring's "CHAIN-RESET MARKER" section states the exact
    caller contract this module implements: "call `write_chain_reset_
    marker()` BEFORE physically deleting any `siem_events` rows."

===========================================================================
BREAK_GLASS INTERPRETATION -- disclosed prominently, per this task's own
dispatch ("if break_glass's definition is ambiguous... implement the
narrowest defensible reading and DISCLOSE the interpretation")
===========================================================================
The dispatch's own framing hypothesized a possible "emergency variant" of
`break_glass` "with its own distinct audit trail," distinct from an ordinary
purge. That hypothesis was checked directly against every source this
module cites above (governing §6.3, §8.1, §10, §24; the SIEM design's own
integration document; the Sukuna review's AR-07/C7 text) and against a
targeted search for the word "emergency" in both governing specs (zero
matches). **No source anywhere defines a second, separate "emergency"
purge concept distinct from the ordinary purge operation.** Governing §6.3
defines exactly ONE class named `break_glass` ("key, restore, purge,
factory-reset, or equivalent authority") -- the class name itself is this
system's existing vocabulary for "this action carries break-glass-style
consequence," not a second code path layered on top of a separate "normal"
purge.

**Narrowest defensible reading adopted here:** `break_glass` is the
capability class of the WHOLE purge operation, full stop -- there is no
second, more-emergency tier with a different gate contract. This module
therefore implements exactly ONE shared internal execution path
(`_execute_purge()`), used by both public entry points:

  - `purge_before()` -- bounded deletion (rows with `occurred_at` strictly
    before a caller-supplied cutoff).
  - `purge_all()` -- unbounded deletion (every existing row) -- this is the
    module's own best-effort mapping of the dispatch's "break_glass path"
    test item onto something the sources actually support: `purge_all` is
    the most consequential invocation of the one class §6.3 already
    defines, matching that class's own "factory-reset-equivalent" framing
    more closely than a bounded cleanup purge does. It is NOT a distinct
    gate contract, NOT a distinct audit-trail SHAPE, and NOT a second
    capability class -- both functions require the identical
    `PurgeConfirmationToken` contract and write the identical two-part
    audit trail (chain-reset marker + purge-fact event) described below.

The "distinct audit trail" language in governing §8.1/AR-07 is fully
satisfied by the two-part trail every purge (bounded or full) already
writes: (1) the chain-reset marker (`system.chain_reset`, UI-80), which is
what makes a legitimate purge "never visually indistinguishable... from the
tamper condition," and (2) the purge-fact event (`system.ledger_purged`,
this module) recording the operation and its count. No THIRD, separate
"emergency" trail exists in the sources, so none is invented here.

**Disclosed explicitly for Megumi's review**, per the dispatch's own
instruction, rather than silently picked.

===========================================================================
CONFIRMATION-TOKEN CONTRACT -- structural only, not a policy engine
===========================================================================
Neither `UI-19` (authorization/break-glass gate enforcement) nor `UI-35`
(`DestructiveConfirmModal`) exists yet (both are later phases -- see
`docs/superpowers/plans/2026-08-09-cortex-ui-engineering-plan.md` row
UI-88's own "Scheduling note"). This module cannot perform real password
re-verification, terminal step-up code validation, or backup-status
inspection -- those require components (the owner-identity store, a
terminal-launcher IPC channel, a backup subsystem) this module has no
business reaching into (the same RISK REGISTER ITEM 3 discipline `store.py`/
`audit.py`/`audit_chain.py` already establish: this module touches ONLY the
already-open `control.db` connection its caller provides).

What this module CAN and DOES enforce, structurally: `purge_before()`/
`purge_all()` REFUSE to run without a well-formed `PurgeConfirmationToken`
-- a typed dataclass the future UI-19/UI-35 layer is responsible for
constructing only after it has genuinely completed all four governing §6.3
gates. There is no way to call either public function without ALSO
supplying (or forging) one of these tokens; a missing, wrong-shaped, or
structurally incomplete token is a REFUSAL (a typed `PurgeResult(ok=False,
refusal_reason=...)` -- the documented "expected failure" path, never an
exception), not a crash and not a silent no-op that pretends to succeed.

Temporal freshness (e.g. "was the password verified within the last N
minutes") is explicitly OUT OF SCOPE for this module -- that judgment
requires a clock policy and a live authorization session this backend
capability does not have access to, and belongs to UI-19's future runtime
enforcement layer, not to this dormant capability's structural gate.

===========================================================================
ATOMICITY -- marker + delete + purge-fact event as ONE transaction
===========================================================================
The dispatch requires: "failure mid-purge = nothing deleted, no marker."
`write_chain_reset_marker()` and the purge-fact `audit.record_event()` call
both go through `audit.record_event()`, which used to issue its own
unconditional `BEGIN IMMEDIATE`/`COMMIT` -- incompatible with nesting inside
this module's own transaction (SQLite has no nested-transaction primitive).
Rather than duplicating `record_event()`'s INSERT logic here (a second
writer into `siem_events`, exactly what `audit.py`'s own "one schema,
enforced twice, never a second looser path" discipline forbids), this
task made a small, disclosed, backward-compatible change to
`audit.record_event()` itself: it now detects an already-open transaction
via `conn.in_transaction` and, when nested, skips its own transaction
management -- see that function's own updated docstring ("NESTED-TRANSACTION
SUPPORT") for the full rationale. This module is therefore the sole owner
of the transaction boundary: it issues ONE `BEGIN IMMEDIATE`, performs the
count, the marker write, the deletion, and the purge-fact event write, and
COMMITs once -- or ROLLBACKs the entire operation on any exception, leaving
neither a partial deletion nor an orphaned marker.

===========================================================================
CHAIN VALIDITY FOR BOUNDED PURGE -- a finding made empirically while TDD'ing
this task, not anticipated by the dispatch, disclosed here prominently
===========================================================================
A naive `purge_before()` -- delete only rows with `occurred_at` before the
cutoff, leave newer rows in place untouched -- FAILS the dispatch's own
required test ("chain verifies as reset-not-broken afterward") whenever any
row survives the cutoff. The reason is structural, not a bug in this
module's SQL: a surviving row's `prev_hash` column is immutable once
written and still points at its ORIGINAL predecessor. If that predecessor
is deleted, `audit_chain.verify_chain()` -- by design, per that module's
own docstring ("any row deleted out of the middle of the chain... break[s]
the link at the position of the immediately FOLLOWING surviving row") --
reports `"broken"` for the survivor, because nothing in `verify_chain()`'s
walk resets its expectation for a PRE-EXISTING row that merely happens to
outlive a deletion elsewhere. The chain-reset marker only resets the
walk's running baseline for rows encountered AFTER the marker itself
(insertion order) -- it cannot retroactively repair a survivor's
already-written, now-dangling `prev_hash`. A "broken" result for a
LEGITIMATE, fully-authorized purge is exactly the failure mode C7 exists to
prevent (indistinguishable from tampering), so this is a genuine
architectural constraint of the existing UI-80 hash-chain design applied to
ANY purge that leaves survivors, not merely an edge case to work around
narrowly.

**Resolution adopted (disclosed for Megumi's review, not silently
engineered around):** both `purge_before()` and `purge_all()` clear the
ENTIRE `siem_events` table, write the marker, then RE-ANCHOR every
surviving row (rows that were NOT within the purge's own bound) through
`audit.record_event()` -- the same sole authoritative writer everything else
in this module uses -- preserving each survivor's exact original
`event_id`/`occurred_at`/content (so no data is lost, and no EXPORTED
disclosure changes -- `prev_hash` is a purely local integrity mechanism,
never part of the portable/exported event per SIEM design §3.2) while
computing a genuinely fresh, chain-valid `prev_hash` anchored on the marker
(the first survivor) or the previously re-anchored survivor (subsequent
ones). `deleted_count` reflects ONLY the rows genuinely, permanently
destroyed (those within the purge's bound) -- re-anchored survivors are
never counted as deleted. This is not a second writer (Sec2.2 Spoofing's
single-writer invariant holds); it is the existing writer invoked once per
surviving row, exactly the pattern already established for the marker and
the purge-fact event.

**Consequence, also disclosed:** even a `purge_before()` call that matches
ZERO rows (nothing to destroy) still clears and fully re-writes the table,
because doing so uniformly (rather than special-casing "count == 0" as a
no-op) keeps this module to a single code path and avoids a second,
less-tested branch. The marker written in that case still has genuine
meaning -- it is evidence an authorized purge DECISION was made and
executed at that instant, independent of whether anything matched the
bound.

===========================================================================
NO WIRING -- backend-only, per dispatch
===========================================================================
This module is deliberately NOT wired into any CLI, any `cortex_ui/facade/`
module, or any authorization layer. `cortex_ui/facade/__init__.py`'s own
package docstring already discloses that the SIEM/telemetry facade domain
is intentionally absent from the Phase-1 `MODULES` manifest ("belongs to the
Phase-2.6 track (UI-70..UI-88)") -- but the CONCRETE mechanism enforcing
that Phase-1 boundary, `tests/cortex_ui/test_facade_contract.py::
TestModulesManifest::test_no_stray_undeclared_facade_modules`, asserts that
every `*.py` file physically present in `cortex_ui/facade/` matches the
FROZEN 18-item Phase-1 list exactly. Adding a `cortex_ui/facade/siem.py`
module in THIS task -- as the engineering plan's own UI-88 row's "Key files"
column names -- would therefore break that already-Megumi-reviewed Phase-1
contract test, which this task's own dispatched scope (its explicit `KEY
FILE` line names only this module, not `cortex_ui/`) does not authorize
touching. This is disclosed as a genuine, concrete follow-up gap -- not
silently absorbed -- in this task's own report
(`.superpowers/sdd/2026-08-09-cortex-ui-engineering-plan/
task-UI-88-report.md`).

The future facade wrapper (whenever built) should classify both
`purge_before` and `purge_all` as `capability_class="break_glass"`, the
exact same `@capability("break_glass")` pattern `cortex_ui/facade/
reset.py::wipe_store` already establishes for this codebase's other
`break_glass`-class primitive.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..errors import SiemPurgeInvalidRequestError
from . import audit as _audit
from . import audit_chain as _audit_chain

# The new closed-catalogue type this module adds to `audit.TYPE_CATALOGUE`
# (and, for D1/D2 parity, `scripts/siem_emit.py`'s mirror) for the
# purge-fact event -- distinct from `system.chain_reset` (the marker itself,
# UI-80). A `system.ledger_purged` row's `override_reason` carries the
# human-readable scope/count disclosure (see `_build_override_reason()`
# below) -- the closed 17-column envelope has no numeric "count" field, and
# `SEC-SIEM-9.13.0-018` already removed an unratified `extra_fields`
# catch-all for exactly this reason (never reopen that list here).
LEDGER_PURGED_TYPE = "system.ledger_purged"

# The exact phrase a future UI-35 `DestructiveConfirmModal` must have the
# operator type verbatim before constructing a `PurgeConfirmationToken` --
# the "typed consequence confirmation" gate governing §6.3 names literally.
# A public constant so a future caller (and this module's own tests) has a
# single source of truth, never a hard-coded duplicate string.
REQUIRED_CONSEQUENCE_TEXT = "PURGE SIEM LEDGER"

_BEFORE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


@dataclass(frozen=True)
class PurgeConfirmationToken:
    """Typed evidence that governing §6.3's four `break_glass` gates were
    satisfied BEFORE this token was constructed. See module docstring's
    "CONFIRMATION-TOKEN CONTRACT" section -- this module validates only
    STRUCTURAL well-formedness (every field present, correctly shaped, and
    affirmatively true/matching); it never itself verifies a password,
    validates a step-up code, or inspects backup state.

    Fields map 1:1 to the four governing §6.3 gates:
      - `fresh_password_verified_at`: RFC 3339 UTC instant of the fresh
        password re-verification (gate 1) -- UI-19's job to populate
        honestly; this module only checks it is a non-empty string.
      - `step_up_code_verified`: the terminal step-up code check's result
        (gate 2) -- must be `True`.
      - `consequence_confirmation_text`: the exact phrase the operator
        typed (gate 3) -- must equal `REQUIRED_CONSEQUENCE_TEXT` verbatim.
      - `backup_status_acknowledged`: explicit backup-status acknowledgement
        (gate 4) -- must be `True`.
      - `issued_by_install_id`: the opaque install identity that issued
        this token -- must match the `install_id` the purge call itself is
        made under (a token issued for a different install does not
        authorize this install's purge; defense in depth, cheap to check).
    """

    fresh_password_verified_at: str
    step_up_code_verified: bool
    consequence_confirmation_text: str
    backup_status_acknowledged: bool
    issued_by_install_id: str


@dataclass(frozen=True)
class PurgeResult:
    """Typed result every `purge_before()`/`purge_all()` call returns --
    never raises for the confirmation-refusal path (see module docstring).

    `ok=False` means the operation was REFUSED before any transaction was
    opened (`refusal_reason` explains why) -- `deleted_count` is always `0`
    and `reset_marker_event_id`/`purge_event_id` are always `None` in that
    case. `ok=True` means the purge executed and committed successfully.
    """

    ok: bool
    scope: str  # "before" | "all"
    before: "str | None"
    deleted_count: int
    reset_marker_event_id: "str | None"
    purge_event_id: "str | None"
    refusal_reason: "str | None"


def _reject_reason(confirmation, install_id: str) -> "str | None":
    """Structural validation only -- see module docstring. Returns a
    human-readable refusal reason, or `None` if the token is well-formed."""
    if not isinstance(confirmation, PurgeConfirmationToken):
        return (
            "confirmation must be a PurgeConfirmationToken instance "
            "constructed by the UI-19/UI-35 authorization layer after all "
            "four governing Sec6.3 break_glass gates are satisfied"
        )
    if (
        not isinstance(confirmation.fresh_password_verified_at, str)
        or not confirmation.fresh_password_verified_at
    ):
        return "confirmation.fresh_password_verified_at must be a non-empty string"
    if confirmation.step_up_code_verified is not True:
        return "confirmation.step_up_code_verified must be True"
    if confirmation.consequence_confirmation_text != REQUIRED_CONSEQUENCE_TEXT:
        return (
            f"confirmation.consequence_confirmation_text must equal "
            f"{REQUIRED_CONSEQUENCE_TEXT!r} verbatim"
        )
    if confirmation.backup_status_acknowledged is not True:
        return "confirmation.backup_status_acknowledged must be True"
    if (
        not isinstance(confirmation.issued_by_install_id, str)
        or not confirmation.issued_by_install_id
    ):
        return "confirmation.issued_by_install_id must be a non-empty string"
    if confirmation.issued_by_install_id != install_id:
        return (
            "confirmation.issued_by_install_id does not match the install_id "
            "this purge is being executed under"
        )
    return None


def _validate_before(value) -> str:
    if not isinstance(value, str) or not _BEFORE_RE.match(value):
        raise SiemPurgeInvalidRequestError(
            "before must be an RFC 3339 UTC instant shaped like "
            "'YYYY-MM-DDTHH:MM:SSZ' (matching audit.py's own occurred_at "
            "format)"
        )
    return value


def _build_override_reason(scope: str, before: "str | None", deleted_count: int) -> str:
    """Human-readable purge-fact disclosure carried in `override_reason` --
    the closed envelope's only bounded-text field suited to this content
    (SIEM design Sec3.3 allowlist charset: letters, digits, space, and
    '.,;:()\\'"-_/' -- no '='). Kept well under the 200-char bound."""
    if scope == "before":
        return f"siem ledger purge (scope: before {before}); rows removed: {deleted_count}"
    return f"siem ledger purge (scope: all); rows removed: {deleted_count}"


def _execute_purge(
    conn,
    *,
    scope: str,
    before: "str | None",
    confirmation,
    install_id: str,
    session_id: "str | None",
    correlation_id: "str | None",
) -> PurgeResult:
    reason = _reject_reason(confirmation, install_id)
    if reason is not None:
        return PurgeResult(
            ok=False,
            scope=scope,
            before=before,
            deleted_count=0,
            reset_marker_event_id=None,
            purge_event_id=None,
            refusal_reason=reason,
        )

    conn.execute("BEGIN IMMEDIATE")
    try:
        if scope == "before":
            deleted_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM siem_events WHERE occurred_at < ?", (before,)
                ).fetchone()[0]
            )
            survivor_rows = conn.execute(
                "SELECT * FROM siem_events WHERE occurred_at >= ? ORDER BY rowid ASC",
                (before,),
            ).fetchall()
        else:
            deleted_count = int(
                conn.execute("SELECT COUNT(*) FROM siem_events").fetchone()[0]
            )
            survivor_rows = []

        # Snapshot survivors as plain dicts BEFORE the blanket delete below
        # (sqlite3.Row stays valid after a DELETE only until the connection's
        # row cache is invalidated -- copying now is the safe, disclosed
        # choice, not an assumption about cursor lifetime).
        survivors = [dict(row) for row in survivor_rows]

        override_text = _build_override_reason(scope, before, deleted_count)

        # CHAIN VALIDITY FOR BOUNDED PURGE (disclosed design decision, found
        # empirically while TDD'ing this task -- see module docstring for
        # the full "why"): a bounded purge that deletes only the OLD rows
        # while leaving newer SURVIVORS in place with their ORIGINAL,
        # now-dangling prev_hash values would make verify_chain() report
        # "broken" for those survivors (their stored prev_hash still
        # references a predecessor this operation just deleted) --
        # verify_chain()'s marker-reset mechanism only resets the running
        # baseline for rows found AFTER the marker in the walk, never for
        # pre-existing rows that merely happen to survive. That is
        # indistinguishable from the tamper condition C7 exists to rule
        # out, defeating this whole capability's purpose. The fix: clear
        # the table entirely, write the marker, then RE-ANCHOR every
        # survivor through the SAME sole authoritative writer
        # (`audit.record_event()`) -- preserving its exact original
        # content and `event_id` (so no data is lost and no external/
        # exported disclosure changes; `prev_hash` is a purely local
        # integrity mechanism, never exported per SIEM design Sec3.2) but
        # computing a FRESH, genuinely chain-valid `prev_hash` anchored on
        # the marker (or the previously re-anchored survivor). This is
        # NOT a second writer -- every row, including re-anchored
        # survivors, still goes through `record_event()`'s full
        # closed-envelope validation and normal chaining step.
        conn.execute("DELETE FROM siem_events")

        # UI-80's own documented caller contract: write the marker BEFORE
        # any row this operation is responsible for re-establishing.
        marker = _audit_chain.write_chain_reset_marker(
            conn,
            install_id=install_id,
            override_reason=override_text,
            session_id=session_id,
            correlation_id=correlation_id,
        )

        for row in survivors:
            _audit.record_event(
                conn,
                event_class=row["event_class"],
                type=row["type"],
                severity=row["severity"],
                source_component=row["source_component"],
                install_id=row["install_id"],
                event_id=row["event_id"],
                occurred_at=row["occurred_at"],
                session_id=row["session_id"],
                correlation_id=row["correlation_id"],
                issue_id=row["issue_id"],
                outcome=row["outcome"],
                error_detail_code=row["error_detail_code"],
                path_scope=row["path_scope"],
                override_reason=row["override_reason"],
                git_ref=row["git_ref"],
            )

        purge_event = _audit.record_event(
            conn,
            event_class="system",
            type=LEDGER_PURGED_TYPE,
            severity="warning",
            source_component="siem_pipeline",
            install_id=install_id,
            outcome="allowed",
            override_reason=override_text,
            session_id=session_id,
            correlation_id=correlation_id,
        )

        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    return PurgeResult(
        ok=True,
        scope=scope,
        before=before,
        deleted_count=deleted_count,
        reset_marker_event_id=marker["event_id"],
        purge_event_id=purge_event["event_id"],
        refusal_reason=None,
    )


def purge_before(
    conn,
    *,
    before: str,
    confirmation,
    install_id: str,
    session_id: "str | None" = None,
    correlation_id: "str | None" = None,
) -> PurgeResult:
    """Bounded ledger purge: deletes every `siem_events` row with
    `occurred_at` strictly before `before`. `break_glass` capability class
    (governing Sec6.3/Sec8.1/Sec10; see module docstring's "BREAK_GLASS
    INTERPRETATION").

    Raises `SiemPurgeInvalidRequestError` if `before` is not a well-formed
    RFC 3339 UTC instant -- a caller-contract violation, distinct from the
    confirmation-refusal path (see module docstring's "CONFIRMATION-TOKEN
    CONTRACT"). Never raises for a missing/malformed `confirmation` --
    returns `PurgeResult(ok=False, refusal_reason=...)` instead.
    """
    before = _validate_before(before)
    return _execute_purge(
        conn,
        scope="before",
        before=before,
        confirmation=confirmation,
        install_id=install_id,
        session_id=session_id,
        correlation_id=correlation_id,
    )


def purge_all(
    conn,
    *,
    confirmation,
    install_id: str,
    session_id: "str | None" = None,
    correlation_id: "str | None" = None,
) -> PurgeResult:
    """Unbounded ledger purge: deletes every existing `siem_events` row.
    `break_glass` capability class -- the most consequential invocation of
    the one class governing Sec6.3 defines (see module docstring's
    "BREAK_GLASS INTERPRETATION" for why this module does not treat it as a
    second, distinct gate contract).

    Never raises for a missing/malformed `confirmation` -- returns
    `PurgeResult(ok=False, refusal_reason=...)` instead.
    """
    return _execute_purge(
        conn,
        scope="all",
        before=None,
        confirmation=confirmation,
        install_id=install_id,
        session_id=session_id,
        correlation_id=correlation_id,
    )
