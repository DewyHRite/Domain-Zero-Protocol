"""siem_serialize: pure row-dict -> str/bytes serializers for `siem_events`
export (v9.13.0 UI-82, engineering plan row UI-82,
`docs/superpowers/plans/2026-08-09-cortex-ui-engineering-plan.md` line ~380).

"JSON Lines + CEF + syslog(TCP+TLS) serializers, hand-rolled, no new
dependency; the severity-mapping DECLARED-vs-EFFECTIVE test
(`SEC-SIEM-9.13.0-014`)."

Governing documents:
  - `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
    §7.1 (format list -- JSON Lines/CEF/syslog RFC 5424 ship v9.13.0, OTLP
    deferred), §7.2 (severity mapping must be a single declared table,
    DECLARED-vs-EFFECTIVE tested, never inline per-connector logic --
    `SEC-SIEM-9.13.0-014`), §2.3/§3.3 (log/format injection -- every free-
    text-shaped field is escaped by the OUTPUT FORMAT'S OWN serializer,
    never manual string concatenation -- `SEC-SIEM-9.13.0-003`), §3.2
    (common envelope -- `event_id` is the stable cross-format dedupe key,
    `SEC-SIEM-9.13.0-007`; `prev_hash` is explicitly "Not exported -- this
    is a local-store integrity mechanism, not part of the portable event").
  - `audits/2026-08-10-sukuna-siem-export-amendment-review.md` condition
    **C6**: "syslog transport is TCP+TLS (RFC 5425) only for v9.13.0; plain
    UDP syslog is out of scope, matching what UI-82 already builds" --
    disposed on this module (`docs/superpowers/plans/
    2026-08-09-cortex-ui-engineering-plan.md` §24.4: "UI-82 carries C6 as a
    documentation-alignment note only, since its build scope already
    matches") as a DOCUMENTATION note, no build-scope change: `to_syslog()`
    below has always returned only the octet-counting-framed form this
    module ships for TCP+TLS transport (RFC 6587 §3.4.1 / RFC 5425); there
    is no separate unframed-for-UDP public entry point and none is added.

SCOPE (per this task's dispatch, RISK REGISTER ITEM 3): this module is
PURE COMPUTE. No `sqlite3`/`control.db`/`brain.db` import of any kind, no
`socket` import, no file I/O. Every function takes a plain `dict` (the
shape `cortex.control.audit.record_event()`/`get_event()`/`list_events()`
already return) and returns a `str` or `bytes`. Opening the actual TLS
socket and streaming these framed bytes to a configured destination is
UI-83's scope (the export-connector delivery worker), not this module's --
this module produces bytes, it never transmits them.

CONCURRENCY NOTE: this module reads the `siem_events` row SHAPE (the 17
declared columns `cortex/control/audit.py`/`store.py` establish) but never
imports either of those modules and never opens `control.db` itself --
UI-80's concurrent hash-chain work (`audit.py`, `store.py`) is untouched by
this file. `prev_hash`, when present in a caller-supplied row dict, is
silently ignored by every serializer here (never emitted in any format),
exactly matching the design's "not exported" instruction -- this module
does not need UI-80's chaining logic to be finished to do its own job.

SEVERITY MAPPING (`SEC-SIEM-9.13.0-014`): `SEVERITY_MAP` below is the
SINGLE declared table. `to_cef()`/`to_syslog()` both look up their numeric
severity value from this ONE dict -- neither format function contains its
own inline mapping literal. This is the direct code-level enforcement of
the design's "never inline per-connector logic" rule, and it is what
`tests/brain/test_siem_serializers.py`'s `TestSeverityMappingDeclaredVsEffective`
class verifies: it independently PARSES the numeric severity value back out
of each format's real rendered output (never re-uses this module's own
extension/SD-PARAM-building code to do so) and asserts it equals
`SEVERITY_MAP`'s declared value -- the same "declared constant compared
against runtime-observed behavior, not against a second copy of itself"
shape `tests/brain/test_cortex_control_disclosure_audit.py::TestIdgovGrammarParity`
already established in this package for `audit.py`'s issue_id grammar
mirror.

Chosen scale mapping (this module's own design judgment -- the governing
SIEM design names ONLY the target ranges, "CEF Severity (0-10)" / "syslog
Severity (0-7)", not literal values):
  - CEF (0=lowest, 10=highest, higher number = more severe, standard CEF
    convention bands roughly 0-3 Low / 4-6 Medium / 7-8 High / 9-10 Very
    High): info=2 (Low), warning=5 (Medium), error=8 (High), critical=10
    (Very High).
  - syslog RFC 5424 (0=Emergency..7=Debug, LOWER number = MORE severe --
    the inverse direction from CEF): info=6 (Informational), warning=4
    (Warning), error=3 (Error), critical=2 (Critical). Facility is fixed at
    4 (security/authorization messages, a standard RFC 5424 facility
    number) for every emitted message -- PRI = facility*8 + severity.

NULL-FIELD HANDLING (per format, stated once, tested per format):
  - JSON Lines: every declared field key is ALWAYS present in the emitted
    object, using JSON `null` for an absent optional value. A stable key
    set across every event (rather than a variable one that omits absent
    keys) is the more useful shape for a downstream consumer doing
    schema-based parsing or diffing.
  - CEF: an absent optional field's extension key is OMITTED entirely
    (standard CEF convention -- an empty `key=` pair is not idiomatic and
    some CEF parsers treat it as a parse error).
  - syslog: an absent optional field's SD-PARAM is OMITTED entirely (same
    reasoning as CEF).

DETERMINISM: every function here is a pure function of its `row` argument
-- no wall-clock read, no random ID generation, no environment read. Field
order is a FIXED, explicit tuple in every format (never `dict.items()`
iteration order on the caller-supplied dict), so the same row always
produces byte-identical output.

INJECTION DEFENSE, stated once (`SEC-SIEM-9.13.0-003`): every value this
module places into CEF header/extension positions or a syslog SD-PARAM
value is escaped by this module's OWN escaping helpers
(`_escape_cef_header`/`_escape_cef_extension_value`/`_escape_syslog_sdparam`)
-- never by manual string concatenation of an unescaped field. This holds
even for values this module did not itself validate (this module does not
assume its caller already ran `audit.py`'s charset/length validation --
the escaping here is a second, independent layer, proven directly against
a hostile corpus by UI-85, not merely relied upon transitively through
`audit.py`).
"""
from __future__ import annotations

import json

# `SiemSerializeError`/`SiemSerializeValidationError` are DECLARED in
# `cortex/errors.py` (the project's single shared exception/exit-code
# registry -- every other `cortex/control/*.py` module's errors live there
# too, e.g. `AuditValidationError`, `DisclosureValidationError`) and
# imported here, never redefined locally. A local redefinition of the same
# class name would silently produce a SECOND, distinct exception class that
# `except SiemSerializeValidationError:`/`pytest.raises(...)` callers
# importing from `cortex.errors` could never actually catch.
from ..errors import SiemSerializeValidationError  # noqa: F401 (re-exported)


# ---------------------------------------------------------------------------
# Field shape (SIEM design §3.2 common envelope, minus prev_hash)
# ---------------------------------------------------------------------------

# The 8 NOT NULL columns in the `siem_events` DDL (store.py) -- every
# serializer requires these to be present before it will emit anything.
REQUIRED_FIELDS = (
    "event_id",
    "schema_version",
    "occurred_at",
    "event_class",
    "type",
    "severity",
    "source_component",
    "install_id",
)

# The 8 nullable columns. `prev_hash` is deliberately NOT in this tuple --
# see module docstring's "CONCURRENCY NOTE": it is never read or emitted by
# any function in this module, even if present in the caller's row dict.
OPTIONAL_FIELDS = (
    "session_id",
    "correlation_id",
    "issue_id",
    "outcome",
    "error_detail_code",
    "path_scope",
    "override_reason",
    "git_ref",
)

# Fixed, explicit emission order for every format (determinism -- see
# module docstring). This is the JSON Lines key order and the CEF/syslog
# extension/SD-PARAM emission order alike.
_EXPORT_FIELD_ORDER = REQUIRED_FIELDS + OPTIONAL_FIELDS

# `SEC-SIEM-9.13.0-014`: the ONE declared severity->numeric-scale table.
# See module docstring "SEVERITY MAPPING" for the chosen values and why.
SEVERITY_MAP: "dict[str, dict[str, int]]" = {
    "info": {"cef": 2, "syslog": 6},
    "warning": {"cef": 5, "syslog": 4},
    "error": {"cef": 8, "syslog": 3},
    "critical": {"cef": 10, "syslog": 2},
}

# Fixed RFC 5424 facility for every emitted syslog message: 4 =
# security/authorization messages (a standard facility number, not this
# project's invention). PRI = facility*8 + syslog-severity.
_SYSLOG_FACILITY = 4

# `siem_export_destinations.type` enum (SIEM design §8.1) this module's
# public surface matches, so a future caller (UI-83) can dispatch on the
# same string a destination row already carries.
SUPPORTED_FORMATS = ("json_lines", "cef", "syslog")


def _validate_row(row: dict) -> None:
    if not isinstance(row, dict):
        raise SiemSerializeValidationError(
            f"row must be a dict, got {type(row).__name__}"
        )
    missing = [f for f in REQUIRED_FIELDS if row.get(f) in (None, "")]
    if missing:
        raise SiemSerializeValidationError(
            f"row is missing required field(s): {sorted(missing)}"
        )


def _severity_scale(severity: str, scale: str) -> int:
    entry = SEVERITY_MAP.get(severity)
    if entry is None:
        raise SiemSerializeValidationError(
            f"severity {severity!r} is not one of the declared "
            f"SEVERITY_MAP keys {sorted(SEVERITY_MAP)!r} -- no {scale} "
            f"severity value can be looked up"
        )
    return entry[scale]


# ---------------------------------------------------------------------------
# JSON Lines
# ---------------------------------------------------------------------------


def to_json_lines(row: dict) -> bytes:
    """One JSON object per event, UTF-8 encoded, terminated by a single
    trailing `\\n` -- the "JSON Lines" convention. Native representation of
    the common envelope (SIEM design §7.1): no reshaping, no renaming.

    Every declared field is present (see module docstring "NULL-FIELD
    HANDLING") -- absent optional values are emitted as JSON `null`.

    Injection safety: Python's `json` module escapes every control
    character (including `\\n`/`\\r`/NUL) inside a JSON string by
    construction -- this is the format's OWN serializer doing the
    escaping, not a hand-rolled step, satisfying `SEC-SIEM-9.13.0-003` for
    this format the same way the hand-rolled CEF/syslog escapers do for
    theirs.
    """
    _validate_row(row)
    obj = {field: row.get(field) for field in _EXPORT_FIELD_ORDER}
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=False)
    return (text + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# CEF (Common Event Format)
# ---------------------------------------------------------------------------

_CEF_VERSION = "0"
_CEF_DEVICE_VENDOR = "DomainZeroProtocol"
_CEF_DEVICE_PRODUCT = "Cortex"

# Extension key names, one per exported field (fixed mapping, never
# generated dynamically from caller input).
_CEF_EXTENSION_KEYS = {
    "event_id": "eventId",
    "schema_version": "schemaVersion",
    "occurred_at": "occurredAt",
    "event_class": "eventClass",
    "source_component": "sourceComponent",
    "install_id": "installId",
    "session_id": "sessionId",
    "correlation_id": "correlationId",
    "issue_id": "issueId",
    "outcome": "outcome",
    "error_detail_code": "errorDetailCode",
    "path_scope": "pathScope",
    "override_reason": "overrideReason",
    "git_ref": "gitRef",
}


def _escape_cef_header(value: str) -> str:
    """CEF header-field escaping: backslash and pipe are the two characters
    the CEF spec requires escaped in a header field (backslash escaped
    FIRST so a newly-inserted backslash from the pipe rule is never
    re-escaped). Control characters are stripped outright -- never
    eligible in a header field."""
    out = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "|":
            out.append("\\|")
        elif ord(ch) < 0x20:
            continue
        else:
            out.append(ch)
    return "".join(out)


def _escape_cef_extension_value(value: str) -> str:
    """CEF extension-value escaping: backslash and `=` are the two
    characters the CEF spec requires escaped in an extension value.
    Newline/carriage-return are encoded as the literal two-character
    sequences `\\n`/`\\r` (CEF's own convention for embedding them inline)
    rather than left as raw bytes that could be mistaken for an
    extension-pair separator by a naive line-oriented parser. Other
    control characters (NUL, etc.) are stripped -- never eligible."""
    out = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "=":
            out.append("\\=")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 0x20:
            continue
        else:
            out.append(ch)
    return "".join(out)


def to_cef(row: dict) -> str:
    """`CEF:Version|Device Vendor|Device Product|Device Version|Signature
    ID|Name|Severity|Extension`.

      - Device Version: the event's own `schema_version` (the envelope's
        schema version, NOT this project's release version -- decoupled
        deliberately so this module never needs an edit when the protocol
        version changes; see the module docstring's own version-independence
        note in the class docstring above).
      - Signature ID / Name: the event `type` (a closed-catalogue enum
        value, e.g. `gate.override_used`) -- used for both, since the
        catalogue values are already human-legible and a second free-text
        "Name" would be exactly the kind of un-reviewed second rendering
        path this project's design culture rejects.
      - Severity: looked up from the ONE declared `SEVERITY_MAP` (see
        module docstring, `SEC-SIEM-9.13.0-014`).
      - Extension: `key=value` pairs, space-separated, one per present
        field (`_CEF_EXTENSION_KEYS` order == `_EXPORT_FIELD_ORDER`),
        `severity` itself excluded (already in the fixed header position).
        Absent optional fields are omitted entirely (module docstring
        "NULL-FIELD HANDLING").
    """
    _validate_row(row)
    severity = row["severity"]
    cef_severity = _severity_scale(severity, "cef")

    header = "|".join(
        [
            f"CEF:{_CEF_VERSION}",
            _escape_cef_header(_CEF_DEVICE_VENDOR),
            _escape_cef_header(_CEF_DEVICE_PRODUCT),
            _escape_cef_header(str(row["schema_version"])),
            _escape_cef_header(str(row["type"])),
            _escape_cef_header(str(row["type"])),
            str(cef_severity),
        ]
    )

    pairs = []
    for field in _EXPORT_FIELD_ORDER:
        if field in ("severity", "type"):
            continue  # severity -> header position; type -> Signature ID/Name
        value = row.get(field)
        if value is None:
            continue
        key = _CEF_EXTENSION_KEYS[field]
        pairs.append(f"{key}={_escape_cef_extension_value(str(value))}")

    return header + "|" + " ".join(pairs)


# ---------------------------------------------------------------------------
# syslog RFC 5424, TCP+TLS octet-counting framed (RFC 6587 §3.4.1 / RFC
# 5425) -- C6: TCP+TLS only for v9.13.0, no UDP entry point.
# ---------------------------------------------------------------------------

_SYSLOG_VERSION = "1"
_SYSLOG_APP_NAME = "domain-zero-protocol"
# RFC 5424's OWN documentation-example Private Enterprise Number. This
# project holds no registered PEN. Disclosed residual (same pattern as
# `SEC-SIEM-9.13.0-013`'s disclosed plaintext-at-rest posture): flagged for
# a future increment to obtain and configure a real PEN rather than left
# to look like an oversight.
_SYSLOG_SD_ID = "dzpSiem@32473"

# SD-PARAM names, one per exported field (fixed mapping, mirrors
# _CEF_EXTENSION_KEYS's field coverage exactly).
_SYSLOG_SD_PARAMS = {
    "event_id": "eventId",
    "schema_version": "schemaVersion",
    "occurred_at": "occurredAt",
    "event_class": "eventClass",
    "type": "type",
    "source_component": "sourceComponent",
    "install_id": "installId",
    "session_id": "sessionId",
    "correlation_id": "correlationId",
    "issue_id": "issueId",
    "outcome": "outcome",
    "error_detail_code": "errorDetailCode",
    "path_scope": "pathScope",
    "override_reason": "overrideReason",
    "git_ref": "gitRef",
}


def _escape_syslog_sdparam(value: str) -> str:
    """RFC 5424 §6.3.3 SD-PARAM-VALUE escaping: `"`, `\\`, and `]` MUST be
    backslash-escaped. This module additionally escapes `\\n`/`\\r` as the
    literal two-character sequences `\\n`/`\\r` and strips other control
    characters -- STRICTER than the bare RFC minimum (the RFC does not
    forbid raw control characters in an SD-PARAM value), a deliberate,
    disclosed choice: this project's own log-injection posture
    (`SEC-SIEM-9.13.0-003`) treats a literal embedded newline as unsafe for
    any downstream line-oriented consumer, even though the wire framing
    itself (octet-counted, not LF-delimited) would not itself be broken by
    one."""
    out = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "]":
            out.append("\\]")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 0x20:
            continue
        else:
            out.append(ch)
    return "".join(out)


def _sanitize_header_token(value: str, max_len: int) -> str:
    """syslog HEADER fields (HOSTNAME/APP-NAME/PROCID/MSGID) are
    space-delimited PRINTUSASCII tokens (RFC 5424 §6): any embedded space
    or non-printable-ASCII character would corrupt the header's field
    boundaries, not just look wrong. Strips every character outside
    PRINTUSASCII (0x21-0x7E), truncates to the field's own RFC-declared max
    length, and falls back to the syslog NILVALUE (`-`) if nothing
    survives -- never silently emits a malformed, unbounded, or
    space-containing header token."""
    kept = "".join(ch for ch in value if "\x21" <= ch <= "\x7e")
    kept = kept[:max_len]
    return kept if kept else "-"


def _build_syslog_message(row: dict) -> bytes:
    severity = row["severity"]
    syslog_severity = _severity_scale(severity, "syslog")
    pri = _SYSLOG_FACILITY * 8 + syslog_severity

    # `occurred_at` is a HEADER field (RFC 5424 §6.2.3 TIMESTAMP), placed
    # here as a raw string, same as HOSTNAME/APP-NAME/MSGID -- it MUST go
    # through the same `_sanitize_header_token` treatment those three
    # already receive (SEC-SIEM-9.13.0-003, UI-85 negative-corpus finding
    # F1): `occurred_at` is caller-supplied (`audit.record_event()`'s own
    # `occurred_at` parameter only checks "non-empty string", no charset/
    # format validation -- see `cortex/control/audit.py`), so an
    # unsanitized value placed raw into this space-delimited header could
    # inject extra HEADER tokens, shifting HOSTNAME/APP-NAME/PROCID/MSGID/
    # STRUCTURED-DATA out of position for any downstream parser. A
    # well-formed RFC 3339 timestamp is unaffected (every one of its
    # characters is already within `_sanitize_header_token`'s PRINTUSASCII
    # allowlist), so this is a pure hardening addition with no behavior
    # change for any value this module's own tests or a real audit-written
    # row ever produces.
    timestamp = _sanitize_header_token(str(row["occurred_at"]), 64)
    hostname = _sanitize_header_token(str(row["install_id"]), 255)
    app_name = _sanitize_header_token(_SYSLOG_APP_NAME, 48)
    proc_id = "-"
    msg_id = _sanitize_header_token(str(row["type"]), 32)

    sd_params = []
    for field in _EXPORT_FIELD_ORDER:
        if field in ("severity", "type"):
            continue  # already in header (PRI / MSGID)
        value = row.get(field)
        if value is None:
            continue
        name = _SYSLOG_SD_PARAMS[field]
        sd_params.append(f'{name}="{_escape_syslog_sdparam(str(value))}"')

    structured_data = f"[{_SYSLOG_SD_ID} {' '.join(sd_params)}]"

    header = (
        f"<{pri}>{_SYSLOG_VERSION} {timestamp} {hostname} "
        f"{app_name} {proc_id} {msg_id} {structured_data}"
    )
    return header.encode("utf-8")


def to_syslog(row: dict) -> bytes:
    """RFC 5424 syslog message, octet-counting-framed for TCP+TLS transport
    (RFC 6587 §3.4.1 / RFC 5425) -- `"<octet-count> <syslog-message>"`.
    TCP+TLS is the only transport this project supports for syslog export
    in v9.13.0 (C6, see module docstring); there is no UDP/unframed public
    entry point.

    No MSG part is emitted (structured-data only) -- the same "closed
    schema, no manual concatenation of unescaped free text into the wire
    format" discipline the CEF serializer follows; every field this
    project's `siem_events` envelope carries already has a dedicated
    SD-PARAM.
    """
    _validate_row(row)
    message = _build_syslog_message(row)
    return f"{len(message)} ".encode("ascii") + message


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


def serialize_event(row: dict, format_name: str) -> bytes:
    """Dispatch to the serializer matching `siem_export_destinations.type`
    (`json_lines`|`cef`|`syslog` -- SIEM design §8.1; `otlp` is a v9.13.0
    non-goal, §7.1, and is not in `SUPPORTED_FORMATS`). `to_cef()` returns
    `str`; encoded to UTF-8 bytes here so every branch of this dispatcher
    returns the same `bytes` type, matching what a delivery worker (UI-83)
    actually writes to a socket."""
    if format_name == "json_lines":
        return to_json_lines(row)
    if format_name == "cef":
        return to_cef(row).encode("utf-8")
    if format_name == "syslog":
        return to_syslog(row)
    raise SiemSerializeValidationError(
        f"format_name must be one of {SUPPORTED_FORMATS!r}, got {format_name!r}"
    )
