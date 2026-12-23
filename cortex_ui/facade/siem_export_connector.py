"""Facade: SIEM export-connector domain -- UI-84 ONLY (task T3.28, v9.13.0
dzp-train train_20260817T210601Z_cortex-ui-full-ship, plan row "SIEM
dashboard/export UX (USER-ruled IN): UI-81 timeline/gate-audit/canned-
alerts/export-status + UI-84 opt-in UX with fresh-password step-up on the 3
transitions").

USER-DIRECTIVE EXPOSURE (2026-08-19, standing directive: "all aspects of
the Cortex UI must stay local so external users are protected"): EVERY
function in this module can trigger, configure, or expand the ONE real
outbound network path this project's Cortex UI has -- `cortex.control.
siem_export.py`'s own module docstring calls it "the full outbound-
exception scope" and "the system's first voluntary outbound network
channel." `SEC-SIEM-9.13.0-001` approved that exception earlier, subject to
conditions C1-C7 (C2/C3/C5 are this task's own, implemented below); the new
USER directive puts that approval under active re-review, decided
separately from this implementation task. This module is therefore
DELIBERATELY, STRUCTURALLY ISOLATED from `cortex_ui.facade.siem_dashboard`
(UI-81, the local-reads-only sibling) so a decision to descope UI-84 costs
exactly: delete this file, delete `cortex_ui/service/api/
siem_export_connector.py`, delete `frontend/cortex-ui/src/screens/siem/
ExportConnectorPanel.tsx` + `siemExportConnectorTransport.ts`, delete their
own test files, remove ONE route-registration line from `cortex_ui/service/
app.py` (once staged) and ONE `<ExportConnectorPanel />` render line from
`SiemDashboardScreen.tsx`. See `siem_dashboard.py`'s own module docstring
SPLIT FROM UI-84 section for the full accounting of what UI-81 keeps
either way (everything -- `list_export_status` degrades honestly to
`destinations: []` with this whole module deleted).

D11 (governing decision, reiterated): this module never writes `siem_events`
in any form -- it mutates `siem_export_destinations`/`siem_export_state`
(via `cortex.control.siem_export`) and `schema_meta` (consent) only. D11
governs the append-only `siem_events` security ledger specifically, not
every table a SIEM-domain module touches.

GOVERNING RULING: `audits/2026-08-10-sukuna-siem-export-amendment-review.md`
condition set for `SEC-SIEM-9.13.0-001` (approved, Sukuna-ratified,
conditions C1-C7). C1/C4/C6/C7 are implemented in `siem_export.py`/UI-82/
UI-83/UI-88 already. **C2, C3, and C5 are this task's own** (verbatim from
that review):

  - **C2** -- destination `endpoint` is validated AT WRITE TIME: refuse
    loopback, link-local, and cloud-metadata address classes by default,
    override-gated. Implemented below by `_reject_unsafe_endpoint()`,
    called from `create_export_destination`/`update_export_destination`
    whenever `endpoint` is being set. `siem_export.py`'s own
    `_parse_endpoint()` explicitly disclaims this exact validation as "C2,
    UI-84's scope, not this module's" -- this is that scope landing.
    Classification uses stdlib `ipaddress` against the LITERAL host if
    `endpoint`'s host segment parses as an IP address (`is_loopback`,
    `is_link_local` -- which already covers the canonical
    `169.254.169.254` cloud-metadata address every major cloud provider
    uses, `is_multicast`, `is_unspecified`). A DNS-name host (not a literal
    IP) is NOT classified here -- this function has no network access and
    performs no DNS resolution; disclosed as an explicit, narrower-than-
    ideal scope boundary, not a silent gap (a hostname-based bypass of this
    specific check is a known limitation, matching `siem_export.py`'s own
    "structural parse only" precedent for the analogous problem).
    Override: `DZP_ALLOW_SIEM_UNSAFE_ENDPOINT=1` (new addition to the
    standing `DZP_ALLOW_*` registry, CLAUDE.md's own table -- this task
    cannot edit CLAUDE.md itself, USER/Gojo authorization needed to add the
    row there; the mechanism is live regardless). Always printed to stderr
    when used, matching every other override in the registry's "never
    silent" discipline. `127.0.0.1:<port>` (a legitimate local test
    collector, governing §8.1's own carve-out) is refused by default and
    requires the SAME override -- no separate carve-out is implemented,
    since the override already exists for exactly this legitimate case.
  - **C3** -- the explainer must be shown and acknowledged at least once
    and persisted as acknowledged, BEFORE ANY outbound attempt INCLUDING a
    "test" send -- not merely before `enabled=true`. Implemented as a
    defense-in-depth SUPERSET of the literal minimum: consent is checked at
    THREE checkpoints -- `create_export_destination`,
    `enable_export_destination`, AND `send_test_export_event` -- not only
    the third (the ruling's own explicit "not merely" framing permits, and
    this module's own judgment favors, checking at every plausible
    precursor to a real outbound attempt, not only the literal minimum
    named). Persistence: a single global (not per-destination)
    `schema_meta` row keyed `siem_export_consent_acknowledged_at` --
    `schema_meta` is the ALREADY-ESTABLISHED generic key/value table this
    package uses for exactly this shape of singleton persisted fact
    (`audit.py::_next_insert_seq()`'s own `siem_events_insert_seq` counter
    row is the existing precedent) -- deliberately NOT a new column on
    `siem_export_destinations` (consent is a one-time, install-wide
    acknowledgement of the export-risk explainer, not a per-destination
    property) and deliberately NOT a `profile.py` preference (that
    module's `PREFERENCE_ALLOWLIST` is OWNED by a different, concurrent
    dispatch group this wave -- `.protocol-state/brain/cortex/control/
    profile.py` is explicitly out of this task's file set; reusing
    `schema_meta` avoids that collision by construction, and needs no new
    DDL migration either, unlike a new dedicated table would).
  - **C5** -- the export-connector status view carries a PERSISTENT,
    UN-DISMISSABLE "TLS verification off" indicator for the life of that
    destination's configuration. Backend evidence lives in the UI-81
    sibling (`siem_dashboard.py::_redacted_destination`, `tls_verify`
    field) -- the frontend (`SiemDashboardScreen.tsx`) renders the
    persistent banner from that already-real-read field; this module adds
    no separate C5 mechanism of its own.

TEST-SEND -- REUSES THE ONLY EXISTING OUTBOUND MECHANISM (disclosed
judgment call): `send_test_export_event()` below calls `siem_export.
deliver_pending(..., max_events=1)` -- the SAME real delivery worker a
future scheduler will eventually drive repeatedly, bounded to at most one
real pending event per call. This is NOT a synthetic, zero-side-effect
connectivity probe with fabricated payload content (building one would be
new backend wire-format/content-generation scope beyond this task's
dispatch, which names `siem_export.py`/`siem_purge.py` as the backends this
task builds routes/facade OVER, not a new emission-type ADDED to them). A
destination with no pending events delivers zero real events and reports
`delivered=0, ok=True` (an honest "nothing to send yet" result, not a
fabricated success). Flagged here explicitly as a disclosed, narrower-than-
"true test event" scope boundary for the next reviewer -- a dedicated
synthetic test-event type is a reasonable future enhancement, not built
here.

STEP-UP (`SEC-SIEM-9.13.0-017` ruling, "the first of the four `break_glass`
gates, taken singly"): this facade layer receives an ALREADY-CONSTRUCTED
`cortex.control.siem_export.StepUpConfirmationToken` from its caller (the
API route, which performs the REAL server-side fresh-password
re-verification via `AuthService.verify_owner_password()` -- see
`cortex_ui/service/api/siem_export_connector.py`'s own module docstring for
the full authz-layer account) and passes it straight through to
`siem_export.py`'s own `create_destination`/`enable_destination`/
`update_destination`, which perform the STRUCTURAL-only validation
`siem_export.py`'s own docstring already documents (never a password check
at this layer -- this module has no more business verifying a password than
`siem_export.py` itself does).
"""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from cortex.control import siem_export as _siem_export

from . import capability

# C3 persistence key -- see module docstring's C3 section for why
# `schema_meta` (not a new column/table, not `profile.py`).
_CONSENT_SCHEMA_META_KEY = "siem_export_consent_acknowledged_at"

# C2 override -- see module docstring's C2 section. New addition to the
# CLAUDE.md `DZP_ALLOW_*` registry; this task cannot edit CLAUDE.md itself
# (USER/Gojo authorization needed for the registry-table row), but the
# mechanism is live and always logged to stderr when used, matching every
# other override in that registry's "never silent" discipline.
DZP_ALLOW_SIEM_UNSAFE_ENDPOINT_ENV = "DZP_ALLOW_SIEM_UNSAFE_ENDPOINT"


def _utc_now_iso() -> str:
    """RFC 3339 UTC instant -- matches this project's established
    per-module self-contained `_utc_now_iso()` convention (`audit.py`/
    `siem_export.py`/`owner_identity.py`/`profile.py` each carry their own
    identically-shaped helper rather than importing one shared copy)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# C3: export consent
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExportConsentRequest:
    conn: Any  # sqlite3.Connection against control.db


@dataclass(frozen=True)
class ExportConsentStatusResult:
    acknowledged: bool
    acknowledged_at: "str | None"


@capability("read")
def get_export_consent_status(request: ExportConsentRequest) -> ExportConsentStatusResult:
    """Whether the export-risk explainer has EVER been acknowledged
    (persisted, `schema_meta`-backed -- see module docstring's C3 section).
    A never-acknowledged install returns `acknowledged=False`, never an
    error -- the expected v9.13.0 shape for an install that has not yet
    opted into SIEM export."""
    row = request.conn.execute(
        "SELECT value FROM schema_meta WHERE key = ?", (_CONSENT_SCHEMA_META_KEY,)
    ).fetchone()
    if row is None:
        return ExportConsentStatusResult(acknowledged=False, acknowledged_at=None)
    return ExportConsentStatusResult(acknowledged=True, acknowledged_at=row[0])


@dataclass(frozen=True)
class ExportConsentAckResult:
    ok: bool
    acknowledged_at: str


@capability("mutate")
def acknowledge_export_consent(request: ExportConsentRequest) -> ExportConsentAckResult:
    """Persist the explainer acknowledgement. Idempotent-safe to call more
    than once -- each call refreshes `acknowledged_at` to now, but
    `acknowledged` was already (and remains) `True` from the first genuine
    acknowledgement; this is a global, install-wide flag, not a per-session
    one, so once true it stays true across sessions/restarts (module
    docstring's C3 section: "persisted as acknowledged")."""
    now = _utc_now_iso()
    request.conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_CONSENT_SCHEMA_META_KEY, now),
    )
    request.conn.commit()
    return ExportConsentAckResult(ok=True, acknowledged_at=now)


_CONSENT_REFUSAL_REASON = (
    "export_consent_required: the SIEM export explainer must be reviewed and "
    "acknowledged before this action (C3, SEC-SIEM-9.13.0-001)"
)


def _consent_refusal(conn: Any) -> "str | None":
    status = get_export_consent_status(ExportConsentRequest(conn=conn))
    if status.acknowledged:
        return None
    return _CONSENT_REFUSAL_REASON


# ---------------------------------------------------------------------------
# C2: endpoint address-class validation
# ---------------------------------------------------------------------------

_UNSAFE_ADDRESS_CLASS_REASON = (
    "endpoint_unsafe_address_class: destination endpoint resolves to a "
    "loopback, link-local, multicast, or unspecified address, which is "
    "refused by default (C2, SEC-SIEM-9.13.0-001) -- set "
    f"{DZP_ALLOW_SIEM_UNSAFE_ENDPOINT_ENV}=1 to override for a legitimate "
    "local test collector"
)


def _endpoint_host(endpoint: str) -> str:
    """Structural `host:port` split -- byte-for-byte the same last-colon
    convention `siem_export.py::_parse_endpoint` already uses (a disclosed,
    pre-existing limitation for bracketed IPv6 literals this function
    inherits rather than silently diverges from)."""
    host, _, _port = endpoint.rpartition(":")
    return host


def _is_unsafe_address(host: str) -> bool:
    """`True` iff `host` parses as a literal IP address in one of C2's
    refused classes. A non-IP (DNS-name) host returns `False` -- see module
    docstring's C2 section for the disclosed DNS-resolution scope
    boundary.

    Bracket handling (`SEC-SIEM-9.13.0-020` remediation): `_endpoint_host()`
    retains RFC 3986 bracket notation (e.g. `"[::1]"`) verbatim -- brackets
    are URI syntax, not part of the address itself, so stdlib
    `ipaddress.ip_address()` rejects them outright and previously fell
    through the `except ValueError: return False` branch, silently
    classifying standard-notation bracketed IPv6 loopback/link-local
    endpoints as safe. Fixed by stripping one well-formed bracket pair
    before classification. A value that *looks* bracketed
    (`host.startswith("[") and host.endswith("]")`) but still fails to
    parse after stripping is deliberately treated as unsafe (fail-closed),
    NOT folded into the disclosed DNS-name passthrough: bracket notation is
    not valid DNS hostname syntax (RFC 1123), so a bracketed-but-unparseable
    value can only be a malformed or adversarial IP-literal attempt, never a
    legitimate DNS name -- silently admitting it would reopen the exact
    silent-bypass shape this fix closes. An UNBRACKETED value that fails to
    parse keeps the original, disclosed DNS-name behavior unchanged."""
    bracketed = host.startswith("[") and host.endswith("]") and len(host) >= 2
    candidate = host[1:-1] if bracketed else host
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return bracketed
    return addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified


def _reject_unsafe_endpoint(endpoint: str) -> "str | None":
    """Returns a refusal-reason string if `endpoint` must be rejected under
    C2, else `None`. Override is ALWAYS logged to stderr when consumed --
    matches the standing `DZP_ALLOW_*` registry's "never silent"
    discipline (CLAUDE.md)."""
    host = _endpoint_host(endpoint)
    if not _is_unsafe_address(host):
        return None
    if os.environ.get(DZP_ALLOW_SIEM_UNSAFE_ENDPOINT_ENV) == "1":
        import sys

        print(
            f"[siem_export_connector] {DZP_ALLOW_SIEM_UNSAFE_ENDPOINT_ENV}=1 override "
            f"consumed for endpoint host {host!r} (C2 bypass, SEC-SIEM-9.13.0-001)",
            file=sys.stderr,
        )
        return None
    return _UNSAFE_ADDRESS_CLASS_REASON


# ---------------------------------------------------------------------------
# Export-destination CRUD (`mutate`, step-up on 3 named transitions)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExportDestinationMutationResult:
    ok: bool
    destination_id: "str | None"
    refusal_reason: "str | None"


@dataclass(frozen=True)
class CreateExportDestinationRequest:
    conn: Any
    step_up: Any  # cortex.control.siem_export.StepUpConfirmationToken
    install_id: str
    type: str
    endpoint: str
    credential_secret: "str | None" = None
    tls_verify: bool = True
    min_severity: "str | None" = None
    event_classes: "list[str] | None" = None
    enabled: bool = False


@capability("mutate")
def create_export_destination(
    request: CreateExportDestinationRequest,
) -> ExportDestinationMutationResult:
    """Create a new export destination. C3 (consent) and C2 (endpoint
    address class) are checked HERE, before `siem_export.create_destination`
    ever runs -- both are REFUSALS (never exceptions), matching
    `siem_export.py`'s own "expected failure, not a crash" convention for
    its own step-up refusal. Step-up itself (ALWAYS required for `create`,
    governing §8.1/§24) is enforced by `siem_export.create_destination`
    unchanged -- this function passes `request.step_up` straight through."""
    consent_refusal = _consent_refusal(request.conn)
    if consent_refusal is not None:
        return ExportDestinationMutationResult(
            ok=False, destination_id=None, refusal_reason=consent_refusal
        )
    endpoint_refusal = _reject_unsafe_endpoint(request.endpoint)
    if endpoint_refusal is not None:
        return ExportDestinationMutationResult(
            ok=False, destination_id=None, refusal_reason=endpoint_refusal
        )
    result = _siem_export.create_destination(
        request.conn,
        step_up=request.step_up,
        install_id=request.install_id,
        type=request.type,
        endpoint=request.endpoint,
        credential_secret=request.credential_secret,
        tls_verify=request.tls_verify,
        min_severity=request.min_severity,
        event_classes=request.event_classes,
        enabled=request.enabled,
    )
    return ExportDestinationMutationResult(
        ok=result.ok, destination_id=result.destination_id, refusal_reason=result.refusal_reason
    )


@dataclass(frozen=True)
class EnableExportDestinationRequest:
    conn: Any
    destination_id: str
    step_up: Any
    install_id: str


@capability("mutate")
def enable_export_destination(
    request: EnableExportDestinationRequest,
) -> ExportDestinationMutationResult:
    """Enable a previously-disabled destination. C3 consent is checked here
    (defense-in-depth checkpoint #2 -- see module docstring's C3 section);
    step-up (ALWAYS required for `enable`, governing §8.1/§24) is enforced
    by `siem_export.enable_destination` unchanged."""
    consent_refusal = _consent_refusal(request.conn)
    if consent_refusal is not None:
        return ExportDestinationMutationResult(
            ok=False, destination_id=request.destination_id, refusal_reason=consent_refusal
        )
    result = _siem_export.enable_destination(
        request.conn,
        request.destination_id,
        step_up=request.step_up,
        install_id=request.install_id,
    )
    return ExportDestinationMutationResult(
        ok=result.ok, destination_id=result.destination_id, refusal_reason=result.refusal_reason
    )


@dataclass(frozen=True)
class DisableExportDestinationRequest:
    conn: Any
    destination_id: str
    install_id: str


@capability("mutate")
def disable_export_destination(
    request: DisableExportDestinationRequest,
) -> ExportDestinationMutationResult:
    """Disable a destination. Ordinary `mutate`, NO step-up, NO consent
    check -- disabling is risk-REDUCING (governing §8.1/§24's own explicit
    ruling, restated by `siem_export.disable_destination`'s own docstring:
    "adding friction to the safer direction is the wrong lesson to teach an
    owner who is trying to turn something off"). This function is a thin,
    unconditional pass-through for exactly that reason."""
    result = _siem_export.disable_destination(
        request.conn, request.destination_id, install_id=request.install_id
    )
    return ExportDestinationMutationResult(
        ok=result.ok, destination_id=result.destination_id, refusal_reason=result.refusal_reason
    )


# Sentinel distinguishing "explicitly clear this field" (None) from "leave
# this field unchanged" (omitted) -- same convention siem_export.py's own
# update_destination() already establishes for these two fields.
_UNCHANGED = ...


@dataclass(frozen=True)
class UpdateExportDestinationRequest:
    conn: Any
    destination_id: str
    install_id: str
    step_up: Any = None
    endpoint: "str | None" = None
    credential_secret: "str | None" = None
    tls_verify: "bool | None" = None
    min_severity: "object" = _UNCHANGED
    event_classes: "object" = _UNCHANGED


@capability("mutate")
def update_export_destination(
    request: UpdateExportDestinationRequest,
) -> ExportDestinationMutationResult:
    """Update an existing destination. C2 (endpoint address class) is
    checked HERE, only when `endpoint` is actually being changed -- matches
    `siem_export.update_destination`'s own "changing egress" conditional
    step-up trigger exactly (`endpoint`/`credential_secret` changes and
    `tls_verify=False` require step-up; every other field is ordinary
    `mutate`). No consent check here
    -- an in-place field edit to an ALREADY-consented, already-existing
    destination is not one of C3's three defense-in-depth checkpoints
    (create / enable / test-send); a bare `tls_verify`/`min_severity`/
    `event_classes` edit does not itself trigger a new outbound attempt."""
    if request.endpoint is not None:
        endpoint_refusal = _reject_unsafe_endpoint(request.endpoint)
        if endpoint_refusal is not None:
            return ExportDestinationMutationResult(
                ok=False, destination_id=request.destination_id, refusal_reason=endpoint_refusal
            )
    result = _siem_export.update_destination(
        request.conn,
        request.destination_id,
        install_id=request.install_id,
        step_up=request.step_up,
        endpoint=request.endpoint,
        credential_secret=request.credential_secret,
        tls_verify=request.tls_verify,
        min_severity=request.min_severity,
        event_classes=request.event_classes,
    )
    return ExportDestinationMutationResult(
        ok=result.ok, destination_id=result.destination_id, refusal_reason=result.refusal_reason
    )


# ---------------------------------------------------------------------------
# Test-send -- see module docstring's TEST-SEND section.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SendTestExportEventRequest:
    conn: Any
    destination_id: str
    install_id: str
    sender: "Callable[..., None] | None" = None
    clock: "Callable[[], Any] | None" = None


@dataclass(frozen=True)
class TestExportSendResult:
    ok: bool
    delivered: int
    gap_detected: bool
    last_error: "str | None"
    refusal_reason: "str | None"


@capability("mutate")
def send_test_export_event(request: SendTestExportEventRequest) -> TestExportSendResult:
    """"Send test" action (C3's own named example of an outbound attempt
    that must not fire without prior consent -- module docstring's C3
    section, defense-in-depth checkpoint #3). Consent is checked HERE,
    BEFORE `siem_export.deliver_pending` is ever called -- no step-up is
    required (test-send is not one of the SEC-SIEM-9.13.0-017 ruling's three
    named step-up transitions: create, enable, change-endpoint-or-
    credential). See module docstring's TEST-SEND section for why this
    reuses `deliver_pending(..., max_events=1)` rather than a synthetic
    probe."""
    consent_refusal = _consent_refusal(request.conn)
    if consent_refusal is not None:
        return TestExportSendResult(
            ok=False,
            delivered=0,
            gap_detected=False,
            last_error=None,
            refusal_reason=consent_refusal,
        )
    report = _siem_export.deliver_pending(
        request.conn,
        request.destination_id,
        install_id=request.install_id,
        sender=request.sender,
        clock=request.clock,
        max_events=1,
    )
    return TestExportSendResult(
        ok=report.ok,
        delivered=report.delivered,
        gap_detected=report.gap_detected,
        last_error=report.last_error,
        refusal_reason=report.refusal_reason,
    )
