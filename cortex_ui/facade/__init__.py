"""cortex_ui.facade -- the Cortex operation facade (governing Sec5.1).

One module per governing-spec Sec10 domain row, per the UI-02 brief's
explicit 18-module list, PLUS one later-declared 19th module (`notifications`
-- see the GOJO DISPOSITION section below) that has no Sec10 row of its own
(the `MODULES` constant below is the single-source manifest that the
contract test and later phases iterate).

CONTROLLER RULING (2026-08-10, disclosed scope boundary): the governing Sec10
table gained a Telemetry row via the Sec24 SIEM amendment AFTER the UI-02
brief was drafted. The SIEM/telemetry facade (`siem.py` / `telemetry`)
belongs to the Phase-2.6 track (UI-70..UI-88) and is intentionally absent
here -- this is a ruled scope boundary, not an omission. `notifications`
(below) is a DIFFERENT case from `telemetry`'s: telemetry was ruled OUT of
this manifest permanently (no facade module exists for it at all, enforced
by `tests/cortex_ui/test_facade_contract.py::TestModulesManifest::
test_telemetry_is_not_in_this_task_by_controller_ruling`); `notifications`
was ruled IN, as the manifest's first genuine 19th member.

GOJO DISPOSITION (2026-08-18, v9.13.0 dzp-train
`train_20260817T210601Z_cortex-ui-full-ship`, wave reconciliation after task
T2.11): `cortex_ui/facade/notifications.py` (task T2.11 -- notification
history + read-state mutations per design decision D5) was built as a new,
correctly-scoped facade module because it has no Sec10 domain row to fold
into (the SAME reason `telemetry` was ruled OUT above -- `diagnostics`/
`storage`/`release` were all considered and rejected as folding targets,
since none is a real capability-semantics fit and `diagnostics.py`'s own
docstring's "all report-builders... read throughout" would be falsified by
a `mutate`-class function merely being present there). Gojo's ruling: "The
closed set exists to catch undeclared strays; this module is reviewed and
attributed, so the correct fix is declaration, not folding." `notifications`
is therefore DECLARED here as the 19th member of `MODULES`, closing the
disclosed `test_no_stray_undeclared_facade_modules` break T2.11's own
dev-notes entry flagged. `tests/cortex_ui/test_facade_contract.py`'s
`EXPECTED_MODULES` is updated the same attributed way (see that file).

Facade contract (task UI-02, Phase 1 skeleton):

- Typed request in (frozen dataclass), typed result out (frozen dataclass).
- Every facade function declares its **capability class** via the
  `capability` decorator -- value verbatim one of governing Sec6.3's four:
  `read` / `mutate` / `destructive` / `break_glass`. The FUNCTION, not the
  module, is the unit of classification. This attribute is the single
  source of truth Phase 3's authorization layer reads.
- Wired functions call the UI-01-extracted `cortex.*` domain functions
  DIRECTLY. The facade never imports the CLI entry point's argument
  parsing, rendering, or process-spawning code (Sec5.1 boundary,
  mechanically enforced by tests/cortex_ui/test_facade_contract.py).
- Where a Sec10 domain row has no extracted backend yet (Phase-2+ net-new
  backends: research/profile/themes/legal, plus named single operations
  elsewhere), the function is a typed STUB (`wired=False`) raising
  NotImplementedError with a phase pointer. No backend logic is invented
  in this task.
"""
from __future__ import annotations

from typing import Callable, TypeVar

# Governing Sec6.3 capability classes, verbatim.
CAPABILITY_CLASSES = frozenset({"read", "mutate", "destructive", "break_glass"})

# Single-source module manifest: one module per governing Sec10 domain row,
# per the UI-02 brief's explicit list (telemetry excluded by controller
# ruling -- see package docstring), PLUS "notifications" -- the manifest's
# 19th, later-declared member (task T2.11 + Gojo's 2026-08-18 wave-
# reconciliation disposition, see package docstring's GOJO DISPOSITION
# section). Appended at the end (git-history-additive, not reordered into
# where a Sec10 row would have put it -- it has none).
#
# RECONCILER MERGE (2026-08-19, v9.13.0 dzp-train
# train_20260817T210601Z_cortex-ui-full-ship, wave P3-G-prime, dispatch
# group G-R): "siem_dashboard" and "siem_export_connector" (task T3.28,
# dispatch group G-B) are declared here as the 20th and 21st members, per
# the SAME "declaration, not folding" precedent Gojo's own GOJO DISPOSITION
# established for "notifications" above -- both are real, reviewed facade
# modules (UI-81/UI-84) with no Sec10 domain row of their own to fold into.
# Staged verbatim from G-B's own dev-notes.md entry; applied here by the
# wave's designated reconciler.
#
# T10.1 (2026-08-22, v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-
# full-ship, Amendment 4): "session_digest" is declared here as the 22nd
# member, per the SAME "declaration, not folding" precedent -- it has no
# Sec10 domain row of its own (its data source is Domain Zero Protocol's
# own `.protocol-state/project-state.json::session_tracking`, never DZP
# Cortex's semantic-memory store; see `cortex_ui/facade/session_digest.py`'s
# own module docstring for the full disclosed divergence from every sibling
# module's `cortex.*`-backed convention).
#
# AMD14-2 (2026-09-09, train row AMD14-2, USER rulings D122/D123/D124):
# "forget" is declared here as the 23rd member, per the SAME "declaration,
# not folding" precedent -- Forget (single-source content removal + a D124
# tombstone) has no Sec10 domain row of its own (Sec10 predates this
# capability entirely); `reset.py` was considered and rejected as a folding
# target because Forget is source-scoped, not scope/install-scoped, and its
# read-class preview function has no analogue anywhere in reset.py's own
# classification scheme (see cortex_ui/facade/forget.py's own module
# docstring for the full rationale).
MODULES = (
    "health",
    "retrieval",
    "memory",
    "research",
    "indexing",
    "graph",
    "release",
    "cache",
    "diagnostics",
    "storage",
    "portability",
    "encryption",
    "recovery",
    "backup",
    "reset",
    "profile",
    "themes",
    "legal",
    "notifications",
    "siem_dashboard",
    "siem_export_connector",
    "session_digest",
    "forget",
)

_F = TypeVar("_F", bound=Callable)


def capability(capability_class: str, *, wired: bool = True) -> Callable[[_F], _F]:
    """Declare a facade function's capability class (governing Sec6.3).

    Fails LOUDLY at import time on a typo -- an unknown value raises
    ValueError the moment the module is imported, so a misclassified
    function can never exist silently.

    `wired=True` means the function calls a UI-01-extracted `cortex.*`
    domain function directly; `wired=False` marks a typed stub whose
    backend lands in a later phase (the stub raises NotImplementedError
    with the phase pointer).
    """
    if capability_class not in CAPABILITY_CLASSES:
        raise ValueError(
            f"unknown capability class {capability_class!r}; allowed values "
            f"(governing Sec6.3, verbatim): {sorted(CAPABILITY_CLASSES)}"
        )

    def _decorate(fn: _F) -> _F:
        fn.capability_class = capability_class  # type: ignore[attr-defined]
        fn.wired = wired  # type: ignore[attr-defined]
        return fn

    return _decorate


def stub_error(operation: str, phase_pointer: str) -> NotImplementedError:
    """Uniform error for typed stubs (backend not yet extracted/built)."""
    return NotImplementedError(
        f"cortex_ui.facade: {operation!r} has no extracted cortex backend "
        f"yet -- delivered in {phase_pointer} (typed stub per task UI-02; "
        "no backend logic is invented at the facade layer)"
    )
