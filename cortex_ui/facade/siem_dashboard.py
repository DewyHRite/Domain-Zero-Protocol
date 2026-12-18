"""Facade: SIEM dashboard domain -- UI-81 ONLY (task T3.28, v9.13.0
dzp-train train_20260817T210601Z_cortex-ui-full-ship, plan row "SIEM
dashboard/export UX (USER-ruled IN): UI-81 timeline/gate-audit/canned-
alerts/export-status + UI-84 opt-in UX with fresh-password step-up on the 3
transitions").

SPLIT FROM UI-84 (2026-08-19, mid-session, USER-mandated): a standing USER
directive landed while this task was in progress -- "all aspects of the
Cortex UI must stay local so external users are protected" -- which puts
`SEC-SIEM-9.13.0-001`'s previously-approved outbound-exception scope (a
REAL outbound TCP+TLS socket to an operator-configured `endpoint`,
`cortex.control.siem_export.py`'s own module docstring: "the full
outbound-exception scope") under active USER re-review. Gojo's coordination
message drew the exact same line this module's own THREE READ SURFACES
section already used to describe its scope: UI-81 (this file) is
"[e]ntirely local reads... unaffected by the directive," while UI-84
(export-destination CRUD, consent, test-send -- the surfaces that use or
expand the outbound path) is NOT. This module was therefore SPLIT into two
fully independent facade modules, effective immediately:

  - `cortex_ui.facade.siem_dashboard` (THIS FILE) -- UI-81 only:
    `list_siem_timeline`, `list_siem_gate_audit`, `list_export_status`.
    Every function here is `read`-class, touches ONLY existing tables via
    existing read primitives, and performs no outbound network action of
    any kind, directly or transitively. `list_export_status` reads
    `siem_export_destinations`/`siem_export_state` (tables UI-84 owns the
    CRUD for) but is itself a passive read -- if UI-84 is entirely removed,
    this function still works, degrading honestly to an empty
    `destinations: []` list (the ordinary "nothing configured yet" state
    every other list view in this codebase already handles the same way,
    not a special case built for this scenario).
  - `cortex_ui.facade.siem_export_connector` (NEW FILE, see its own module
    docstring) -- UI-84 only: consent (C3), destination CRUD (C2 endpoint
    validation, `SEC-SIEM-9.13.0-017` step-up pass-through), and test-send.
    Every function that can trigger, configure, or expand the outbound path
    lives there, in a module THIS file never imports and never depends on.

ZERO SHARED HELPERS BETWEEN THE TWO FILES (the coordination message's own
explicit requirement -- "no shared helper that UI-81 would lose if UI-84 is
dropped... removable by deleting its own files and one route-registration
block"): `siem_export_connector.py` imports `cortex.control.siem_export`
independently; this file does too, for its own unrelated purpose
(`list_export_status`'s read). Neither file imports anything FROM the
other. Deleting `cortex_ui/facade/siem_export_connector.py`,
`cortex_ui/service/api/siem_export_connector.py`,
`frontend/cortex-ui/src/screens/siem/ExportConnectorPanel.tsx`,
`frontend/cortex-ui/src/screens/siem/siemExportConnectorTransport.ts`, and
their own test files, plus ONE route-registration line in
`cortex_ui/service/app.py` (once staged) and ONE `<ExportConnectorPanel />`
render line in `SiemDashboardScreen.tsx`, removes UI-84 completely and
leaves UI-81 fully intact and fully functional -- see
`SiemDashboardScreen.tsx`'s own header for the frontend half of this
guarantee.

RESUME NOTE (2026-08-19, dispatch group G-B): this module was originally
left as an UNREVIEWED, partial, read-only skeleton by an earlier
interrupted instance (168 lines, no route, no screen, no test). The
2026-08-19 Toji delta audit (`audits/2026-08-19-toji-v9-13-0-recent-work-
delta.md`) found it INCOMPLETE on two counts: `IMPL-007` (no API route, no
frontend screen, no test module existed) and `IMPL-008` (the timeline
claimed newest-first but returned `audit.list_events()`'s oldest-first
order unchanged). Both are closed by this file (IMPL-008 directly) and by
`siem_export_connector.py` (IMPL-007's frontend/route vertical, for the
UI-84 half; this file's own vertical closes IMPL-007 for the UI-81 half).

DISCLOSED MANIFEST BOUNDARY (same shape as `cortex_ui.facade.notifications`'s
own MANIFEST STATUS section): `siem`/`telemetry` was ruled OUT of the UI-02
Phase-1 facade skeleton's `MODULES` manifest permanently -- `cortex_ui/
facade/__init__.py`'s own CONTROLLER RULING docstring section: "The SIEM/
telemetry facade... belongs to the Phase-2.6 track (UI-70..UI-88) and is
intentionally absent here." Task T3.28 (plan row UI-81/UI-84) IS that
Phase-2.6 track's dashboard/export-UX task -- this module is that ruling's
own fulfillment, not a violation of it. This module's filename is NOT
`telemetry.py` (the one literal name `test_telemetry_is_not_in_this_task_
by_controller_ruling` forbids), but it IS a new, undeclared file directly
under `cortex_ui/facade/` (and now, after the split, TWO such files), which
`tests/cortex_ui/test_facade_contract.py::TestModulesManifest::
test_no_stray_undeclared_facade_modules`'s closed-set `on_disk ==
sorted(EXPECTED_MODULES)` assertion WILL fail against until `cortex_ui/
facade/__init__.py::MODULES` and that test's own `EXPECTED_MODULES` are
extended with BOTH `"siem_dashboard"` and `"siem_export_connector"` -- both
files this task is barred from editing this wave (T3.22/T3.23/T3.26/T3.27
is this wave's designated reconciler for the closed-set trio). STAGED, not
applied -- see dev-notes.md "Staged reconciler block" for the exact
copy-pasteable diff, now updated for two module names instead of one.

D11 (governing decision): every function here is `read`-class and calls
ONLY the existing `cortex.control.audit`/`cortex.control.siem_export` READ
primitives (`list_events_recent_first`, `list_destinations`) -- this module
never constructs an INSERT/UPDATE against `siem_events` in any form.
`siem_events` has exactly one writer choke point, `cortex.control.
audit.record_event()`, and this module is not it
(`tests/cortex_ui/test_facade_siem_dashboard.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level, mirroring
`cortex_ui/service/api/encryption.py`'s own established D11 test pattern).

THREE READ SURFACES (UI-81):

  - `list_siem_timeline` -- every `siem_events` row, NEWEST-FIRST (`IMPL-008`
    fix, see below), via `cortex.control.audit.list_events_recent_first`. No
    pagination exists at the backend layer today -- this facade passes that
    behavior through unchanged rather than inventing pagination as an
    out-of-scope side quest.
  - `list_siem_gate_audit` -- the SAME rows, newest-first, narrowed to
    `event_class == "gate"` (`cortex.control.audit.EVENT_CLASSES`), i.e.
    the "gate/override audit view" UI-81 names -- filtered in Python (the
    backend has no server-side `WHERE event_class = ?` primitive of its own
    to reuse; adding one would be new backend scope this task disclaims).
  - `list_export_status` -- every configured SIEM export destination joined
    with its own delivery-cursor state (`siem_export_state`), NEVER the
    destination's `credential_ref`, but including `tls_verify` (C5's own
    backend evidence field -- the frontend's persistent TLS-off banner
    depends on it). A PASSIVE READ ONLY: this function performs no outbound
    network action and requires no consent/step-up gate of its own -- it is
    unaffected by the USER directive above.

ORDERING FIX (`IMPL-008`, 2026-08-19 Toji delta audit, MEDIUM): the prior
revision returned `audit.list_events()` (documented oldest-first) unchanged
while claiming newest-first in this same docstring -- a real contract
violation, not a cosmetic one (operators would see the LEAST recent events
first in a security-triage view). Fixed at the query boundary: both
`list_siem_timeline` and `list_siem_gate_audit` now call
`cortex.control.audit.list_events_recent_first()` -- a NEW, DECLARED SIBLING
primitive added to `audit.py` itself (`ORDER BY insert_seq DESC`, a real SQL
`ORDER BY`, not a Python-side reversal of a page), leaving the original
`list_events()` (and every one of its 30+ existing oldest-first callers)
byte-for-byte unchanged. See `audit.py::list_events_recent_first`'s own
docstring for the full "why a sibling function, why `insert_seq`" rationale.
`tests/cortex_ui/test_facade_siem_dashboard.py::TestTimelineOrdering` proves
this with a real multi-row, timestamp-tie-breaking fixture (a test that
would have failed against the prior revision).

CANNED ALERTS -- NO NEW BACKEND (disclosed MVP scope, plan row's own
wording: "canned-alert MVP wiring into the existing notification `system.*`
category"): canned alerts are NOT a fourth read surface here. They ride the
ALREADY-REAL `GET /api/v1/notifications/history` route (`cortex_ui.facade.
notifications.list_notifications`, task T2.11) filtered client-side to
events whose `type` is prefixed `"system."` -- see
`frontend/cortex-ui/src/screens/siem/siemTransport.ts`'s own header for the
wiring. This module does NOT import or call anything in
`cortex_ui.facade.notifications` (that file, and its API route sibling, are
OWNED by a different, concurrent dispatch group this wave -- collision
avoided by construction, not merely by discipline). Building a parallel
SIEM-specific alert feed would duplicate an existing, working read-slice for
no product benefit.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cortex.control import audit as _audit
from cortex.control import siem_export as _siem_export

from . import capability

_EXPORT_STATE_COLUMNS = (
    "last_exported_event_id",
    "last_attempt_at",
    "last_success_at",
    "consecutive_failures",
)


@dataclass(frozen=True)
class SiemEventsRequest:
    conn: Any  # sqlite3.Connection against control.db


@dataclass(frozen=True)
class SiemEventsResult:
    events: list  # list[dict], cortex.control.audit.list_events()'s own row shape


@capability("read")
def list_siem_timeline(request: SiemEventsRequest) -> SiemEventsResult:
    """UI-81 timeline view -- every siem_events row, NEWEST-FIRST
    (`IMPL-008` fix -- see module docstring), via
    cortex.control.audit.list_events_recent_first (read-only, D11)."""
    return SiemEventsResult(events=_audit.list_events_recent_first(request.conn))


@capability("read")
def list_siem_gate_audit(request: SiemEventsRequest) -> SiemEventsResult:
    """UI-81 gate/override-audit view -- siem_events rows narrowed to
    event_class == "gate" (governing Sec6.3's `break_glass`-adjacent
    override/step-up trail), NEWEST-FIRST (`IMPL-008` fix -- see module
    docstring; this view shares the SAME ordering contract as the plain
    timeline, since both are dashboards an operator reads top-down)."""
    events = [
        e for e in _audit.list_events_recent_first(request.conn) if e.get("event_class") == "gate"
    ]
    return SiemEventsResult(events=events)


def _export_state_row(conn: Any, destination_id: str) -> dict:
    row = conn.execute(
        "SELECT last_exported_event_id, last_attempt_at, last_success_at, "
        "consecutive_failures FROM siem_export_state WHERE destination_id = ?",
        (destination_id,),
    ).fetchone()
    if row is None:
        # Same defensive default cortex.control.siem_export._get_export_
        # state() returns for a destination whose state row is somehow
        # absent -- unreachable via that module's own public create path
        # (which always inserts one in the same transaction), but a fresh/
        # never-attempted cursor state is a normal, non-error condition.
        return {
            "last_exported_event_id": None,
            "last_attempt_at": None,
            "last_success_at": None,
            "consecutive_failures": 0,
        }
    return {key: row[key] for key in _EXPORT_STATE_COLUMNS}


def _redacted_destination(dest: dict, conn: Any) -> dict:
    """Every destination field EXCEPT `credential_ref` (module docstring's
    THREE READ SURFACES / export-status bullet) plus the joined delivery
    state. `tls_verify` is DELIBERATELY included -- C5 (SEC-SIEM-9.13.0-001)
    requires a persistent, un-dismissable "TLS verification off" indicator
    on this exact view; the frontend cannot render that indicator without
    this field. A PASSIVE READ of already-persisted configuration -- this
    function performs no outbound network action itself."""
    redacted = {key: value for key, value in dest.items() if key != "credential_ref"}
    redacted["credential_configured"] = dest.get("credential_ref") is not None
    redacted["state"] = _export_state_row(conn, dest["destination_id"])
    return redacted


@dataclass(frozen=True)
class SiemExportStatusResult:
    destinations: list  # list[dict], each a redacted destination + joined state


@capability("read")
def list_export_status(request: SiemEventsRequest) -> SiemExportStatusResult:
    """UI-81 export-destination status view -- every configured destination,
    credential-redacted, joined with its own delivery-cursor state. Returns
    `destinations: []` on an install with none configured (including one
    where UI-84 has been entirely removed) -- an ordinary, meaningful empty
    state, not an error."""
    destinations = [
        _redacted_destination(dest, request.conn)
        for dest in _siem_export.list_destinations(request.conn)
    ]
    return SiemExportStatusResult(destinations=destinations)
