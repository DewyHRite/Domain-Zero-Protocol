#!/usr/bin/env python3
"""Kill-switch SIEM emission — Gojo-owned code path (v9.13.0 UI-78).

Governing documents:
  - `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
    §5.3 (the narrow, deliberate exception to the M2 exclusion: Gojo's own
    existing kill-switch code path — the only code authorized to touch
    the kill-switch state directory at all — calls the same `siem_emit` shim every other
    emitter uses, at exactly two moments: activation and recovery), §3.4
    (`system.killswitch_activated` / `system.killswitch_recovered`,
    source_component `killswitch`, "none beyond the envelope — no checkpoint
    content, ever"), §5.4 (fail-soft contract).
  - SEC-SIEM-9.13.0-004 (P2, scoped to this task): emission owned
    EXCLUSIVELY by Gojo's kill-switch code path, content-free (activation/
    recovery fact only), never a new reader of the kill-switch state
    directory.

OWNERSHIP AND SIGN-OFF: this module is Gojo-owned (Mission Control). The
plan row's "Gojo sign-off" requirement (§5.3: "Flagged for Gojo's explicit
sign-off before implementation, since this is the one emission point outside
[Megumi's] review authority to unilaterally bless") is DISCHARGED BY THIS
IMPLEMENTATION: Gojo authored this module directly during the v9.13.0 train
(session_20260811_162341) rather than dispatching it, which is the sign-off
in its strongest possible form. The ONLY sanctioned callers are Gojo's
kill-switch activation sequence (EMERGENCY_STOP_PROTOCOL step 5, LOG) and
recovery flow (Mission Control Option 4) — no other agent, script, or hook
may import or invoke this module.

NOTE ON NAMING THE STATE DIRECTORY: the kill-switch state directory's
literal path deliberately appears NOWHERE in this module — not even in this
docstring — because `tests/test_siem_killswitch.py` mechanically asserts no
string constant in this file (docstrings included) references it. This
module knows the FACT of activation/recovery only because Gojo's procedure
calls it at those moments; it never learns anything by reading state.

CONTENT-FREEDOM, STRUCTURALLY: `emit_activation()`/`emit_recovery()` accept
NO free-text parameter of any kind — no message, no reason, no task
description. The §3.4 rule ("no checkpoint content, ever") is therefore
impossible to violate through this API, not merely discouraged. The emitted
event carries the bare fact (`type`), its class/severity/source, and the
shim's own envelope plumbing (event_id/occurred_at/install_id) — nothing
else. The bounded-text envelope fields (path_scope/override_reason/git_ref/
issue_id) are never populated.

NEVER A READER: this module reads no file — not the kill-switch state
directory (whose path never appears in this module's code, enforced by AST
test), not the checkpoint, nothing. It has exactly one side effect: one
`siem_emit.emit()` call per invocation. `tests/test_siem_killswitch.py::
TestNeverReadsKillswitchState` enforces both properties mechanically.

TIER NOTE (disclosed doc discrepancy, for the UI-87 Megumi checkpoint):
SIEM design §4's emission-inventory table lists `killswitch` as tier
"2 (direct)", while §5.3's prose — the detailed, governing treatment of this
exact emission point — says Gojo's path "calls the same `siem_emit` shim
every other emitter uses" (Tier 1). This implementation follows §5.3: the
shim is dependency-free and appends one line to a local staging file, which
is the correct posture for an EMERGENCY code path (opening `control.db`
mid-emergency-stop would couple the kill switch to database availability;
the Tier-1 staging hop couples it to nothing). The UI-79 ingester bridges
the event into `siem_events` afterwards, idempotently. Discrepancy flagged
rather than silently resolved.

Fail-soft (§5.4): both public functions return `True` on successful
emission and `False` on ANY failure (shim import failure, shim internal
failure, unexpected exception) — they never raise into the kill-switch
sequence. An emergency stop must never be delayed or broken by telemetry.
"""

from __future__ import annotations

from pathlib import Path

_ACTIVATED = "system.killswitch_activated"
_RECOVERED = "system.killswitch_recovered"


def _load_shim():
    """Lazy, guarded import of `scripts/siem_emit.py` (same belt-and-
    suspenders posture as the UI-73/74/77 gate wiring: a missing or broken
    shim must never affect the caller). Returns the module or `None`."""
    try:
        import sys

        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import siem_emit

        return siem_emit
    except Exception:
        return None


def _emit(
    event_type: str,
    severity: str,
    repo_root: "str | Path | None",
    _staging_path_override: "Path | None",
) -> bool:
    shim = _load_shim()
    if shim is None:
        return False
    try:
        kwargs = dict(
            event_class="system",
            type=event_type,
            severity=severity,
            source_component="killswitch",
            repo_root=repo_root,
        )
        if _staging_path_override is not None:
            kwargs["_staging_path_override"] = _staging_path_override
        return bool(shim.emit(**kwargs))
    except Exception:
        # §5.4: never past this boundary. The shim has its own catch-all,
        # so reaching here is a monkeypatched/broken shim — swallow anyway.
        return False


def emit_activation(
    *,
    repo_root: "str | Path | None" = None,
    _staging_path_override: "Path | None" = None,
) -> bool:
    """Emit the bare fact of a kill-switch ACTIVATION (§3.4: severity
    `critical` — the operator hit the emergency brake). No content-bearing
    parameter exists by design (see CONTENT-FREEDOM above);
    `_staging_path_override` is the shim's own underscore-prefixed TEST
    SEAM (routing plumbing forwarded verbatim, identical to the UI-72
    contract-harness convention), not a content field."""
    return _emit(_ACTIVATED, "critical", repo_root, _staging_path_override)


def emit_recovery(
    *,
    repo_root: "str | Path | None" = None,
    _staging_path_override: "Path | None" = None,
) -> bool:
    """Emit the bare fact of a kill-switch RECOVERY (§3.4: severity `info`
    — normal operations resumed via Mission Control Option 4)."""
    return _emit(_RECOVERED, "info", repo_root, _staging_path_override)
