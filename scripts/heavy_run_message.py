#!/usr/bin/env python3
"""AMD10-79 (FEAT-MULTIINSTALL-9.13.0-004, row E): harness-agnostic message-shape validator
for the four multi-install heavy-run coordination messages defined in
`docs/superpowers/specs/2026-09-22-multi-install-coordination-design.md` section 2.3
(`heavy-run-request`, `heavy-run-grant`, `heavy-run-hold-ack`, `heavy-run-done`).

This module is a pure schema validator ONLY. It does not implement a queue engine, a
coordination-file, a state store, or any network/harness transport (spec s10 row E, s7): it
exists so that a live harness channel (today), a future coordination-file fallback, or a
different harness's own integration can all validate a message against the SAME shared rules
before trusting any of its fields, per spec s2.3's "Validation on receipt"
(`SEC-MULTIINSTALL-9.13.0-P2-002`): an unrecognized `type`/`class`, a non-numeric or
out-of-range duration/TTL field, unexpected extra fields, or a path-shaped label where a short
non-path label is required must reject the WHOLE message -- never partially trusted, never
coerced into a best-effort interpretation.

No third-party dependency (stdlib only: `argparse`, `json`, `math`, `re`, `sys`, `datetime`),
matching the spec's own "dependency-free" instruction and `resource_gate.py`'s style.

`hold_others` framing (`SEC-MULTIINSTALL-9.13.0-P3-005`): a `heavy-run-grant` message's
`hold_others` field is always `true`. This is the coordinator's own REQUEST that every other
opted-in install hold its own heavy runs for now -- restated plainly here and in the CLI help
below so nothing in this module ever reads as an instruction a peer is obligated to follow (spec
s1: "never issues an instruction a peer install is obligated to obey"). The receiving install's
own USER and protocol always governs whether and how it actually holds.

Message shapes (spec s2.3) -- required fields per type, nothing else permitted:

    heavy-run-request
        from            short, non-path label
        class           one of CLASS_VALUES
        expected_duration_minutes   positive number, <= MAX_EXPECTED_DURATION_MINUTES
        requested_at    ISO 8601 UTC timestamp

    heavy-run-grant
        to              short, non-path label
        granted_at      ISO 8601 UTC timestamp
        grant_ttl_minutes   positive number, <= MAX_GRANT_TTL_MINUTES
        hold_others     must be exactly `true` -- the coordinator's own request, not an order

    heavy-run-hold-ack
        from            short, non-path label
        holding_since   ISO 8601 UTC timestamp

    heavy-run-done
        from            short, non-path label
        finished_at     ISO 8601 UTC timestamp
        includes_background   must be exactly `true` -- per spec s2.4, a `done` claiming
                        every background process has also exited; a message that cannot make
                        that claim is not a well-formed `done` at all

Timestamp strictness: only `...Z` or `...+00:00` (exact UTC, zero offset) is accepted. A naive
timestamp (no offset) or a non-UTC offset (e.g. `+05:00`) is rejected outright -- this module
makes no attempt to convert a non-UTC timestamp itself, since a silent conversion is exactly the
kind of "coerced into a best-effort interpretation" spec s2.3 forbids. Fractional seconds are
accepted (Python's `datetime.fromisoformat`, Python 3.11+, parses both `Z` and fractional
seconds natively). An invalid calendar date (e.g. `2026-02-30`) is rejected, never normalized.

Numeric bounds: `expected_duration_minutes` and `grant_ttl_minutes` are documented, deliberately
generous defaults (spec s13 Q5 leaves the exact bound open for the USER): a heavy run's own
estimate is capped at `MAX_EXPECTED_DURATION_MINUTES` (8 hours) as a sanity ceiling against
garbage input, and a grant's own crash-safety TTL is capped tighter, at
`MAX_GRANT_TTL_MINUTES` (2 hours) -- comfortably above the ~60-minute background-shell host
ceiling noted in spec s2.5's own discussion, while still keeping the crash-safety window from
growing unbounded. Both reject `bool` explicitly (`bool` is an `int` subclass in Python --
same discipline as `resource_gate.py`'s own numeric validators), reject non-finite floats
(`NaN`/`Infinity`), and reject non-positive values.

Label strictness: `from`/`to` must be a short, path-free, non-empty, non-whitespace-padded
token (letters, digits, `-`, `_` only, 1-64 characters) -- never a filesystem path, and never a
label carrying leading/trailing whitespace or punctuation that could be used to smuggle
structure into a field the spec calls "a short, non-path label -- never a full path".

Exit codes (CLI):
    0   EXIT_VALID     -- the message passed schema validation
    1   EXIT_INVALID   -- the message is well-formed JSON/input but failed schema validation
    64  EXIT_USAGE_ERROR -- a CLI-level mistake (bad flag, unreadable --file path), distinct
                            from a well-formed-but-invalid MESSAGE, matching
                            `resource_gate.py`'s own EX_USAGE convention (sysexits.h)
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import datetime, timedelta
from typing import Optional


# ---------------------------------------------------------------------------
# Declared constants (spec s2.3)
# ---------------------------------------------------------------------------

MESSAGE_TYPES = {
    "heavy-run-request",
    "heavy-run-grant",
    "heavy-run-hold-ack",
    "heavy-run-done",
}

# The eight heavy-run classes named in spec s2.1/s2.3's "class" field.
CLASS_VALUES = {
    "test-suite",
    "build",
    "playwright",
    "wsl-posix",
    "release-gate",
    "candidate-tree-measurement",
    "cortex-index",
    "service-start-or-hydration",
}

# Sanity ceilings, not policy -- spec s13 Q5 leaves the exact grant-TTL bound open for the
# USER; these are conservative, documented defaults a caller may treat as provisional.
MAX_EXPECTED_DURATION_MINUTES = 480  # 8 hours
MAX_GRANT_TTL_MINUTES = 120  # 2 hours -- above the ~60-min background-shell ceiling (s2.5)

# SEC-HEAVYRUNMSG-9.13.0-P3-001 (Megumi Tier 2 review, AMD10-79 remediation pass): a legitimate
# coordination message is a few hundred bytes at most, so the raw --file/stdin content is bounded
# BEFORE json.loads ever sees it, rather than read into memory without limit. For --file this is
# a true byte bound (the file is opened and read in binary mode, up to MAX_INPUT_BYTES + 1 bytes,
# before any UTF-8 decoding is attempted). For stdin this module reads MAX_INPUT_BYTES + 1
# CHARACTERS rather than bytes -- `sys.stdin` is a text stream, and this module's own pinned test
# suite (test_stdin_input_is_read_when_no_file_given) exercises stdin via `monkeypatch.setattr(sys,
# "stdin", io.StringIO(...))`, a text-only substitute with no `.buffer` attribute to read raw bytes
# from. Every message field this module accepts (labels, timestamps, enum strings, numbers) is
# ASCII, so the char/byte distinction is immaterial in practice for a legitimate message; it only
# matters for an oversized/adversarial one, which is rejected either way. This is disclosed here
# rather than silently treated as a true byte bound on both paths.
MAX_INPUT_BYTES = 65536  # 64 KiB

_MAX_LABEL_LENGTH = 64
# Letters, digits, '-', '_' only; 1-64 chars; no leading/trailing whitespace (whitespace is
# simply not in the allowed character class, so a padded label fails the full-string anchor).
_LABEL_RE = re.compile(r"\A[A-Za-z0-9](?:[A-Za-z0-9_-]{0,62}[A-Za-z0-9])?\Z")

# SEC-HEAVYRUNMSG-9.13.0-P2-002: bounds on any attacker-controlled value echoed into an error
# string (a field value's repr, or an unexpected field's key name) -- see _truncate_for_display.
_MAX_DISPLAY_LENGTH = 80
# Cap on how many individual "unexpected field" errors validate() lists by name; beyond this, a
# single summary line reports the remaining count instead of one error per key. Protects both the
# human-readable and --json output from growing unbounded when a message carries many junk keys.
_MAX_UNEXPECTED_FIELDS_LISTED = 10


# ---------------------------------------------------------------------------
# Field-level validators -- each takes the raw value, returns bool.
# ---------------------------------------------------------------------------


def _validate_label(value) -> bool:
    if not isinstance(value, str):
        return False
    if len(value) > _MAX_LABEL_LENGTH:
        return False
    return bool(_LABEL_RE.match(value))


def _validate_class(value) -> bool:
    return isinstance(value, str) and value in CLASS_VALUES


def _is_valid_bounded_positive_number(value, max_value: float) -> bool:
    """Reject bool (an int subclass), non-numeric, non-finite, non-positive, or
    above-the-ceiling values. Matches `resource_gate.py`'s own numeric-validation
    discipline."""
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return False
    if value <= 0:
        return False
    if value > max_value:
        return False
    return True


def _validate_expected_duration_minutes(value) -> bool:
    return _is_valid_bounded_positive_number(value, MAX_EXPECTED_DURATION_MINUTES)


def _validate_grant_ttl_minutes(value) -> bool:
    return _is_valid_bounded_positive_number(value, MAX_GRANT_TTL_MINUTES)


def _validate_utc_timestamp(value) -> bool:
    """ISO 8601, strictly UTC (`Z` or `+00:00` only). Rejects naive timestamps, non-UTC
    offsets, invalid calendar dates, and non-string input. Never silently normalizes."""
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        return False
    offset = parsed.utcoffset()
    if offset is None or offset != timedelta(0):
        return False
    return True


def _truncate_for_display(value, max_length: int = _MAX_DISPLAY_LENGTH) -> str:
    """Render `value` as a bounded, repr-escaped string safe to embed in an error message.

    SEC-HEAVYRUNMSG-9.13.0-P2-002: an attacker-controlled field value or unexpected-field key
    can be arbitrarily long (a single overlong string in an otherwise well-formed message is
    enough -- no crafted nesting or encoding needed). Every place validate() echoes a raw
    message value or key into an error string goes through here, so no error string -- in the
    human-readable CLI path or the --json payload -- can ever carry an unbounded payload
    verbatim. Truncation uses `repr()` first (so control characters and quoting stay visible
    and unambiguous) and only then trims to `max_length`, with a trailing marker."""
    text = repr(value)
    if len(text) > max_length:
        return text[:max_length] + "...<truncated>"
    return text


def _validate_fixed_true(value) -> bool:
    """The field must be the literal boolean `True` -- not `1`, not `"true"`, not `False`.
    Used for `hold_others` (the coordinator's own restated request, always `true` per spec
    s2.3) and `includes_background` (a `done` that cannot honestly claim every background
    process has exited is not a well-formed `done` at all, per spec s2.4)."""
    return type(value) is bool and value is True


# ---------------------------------------------------------------------------
# Per-type schema: field name -> validator. Every field listed is REQUIRED; no field
# outside a type's own schema (plus the universal "type" field) is permitted.
# ---------------------------------------------------------------------------

_SCHEMAS = {
    "heavy-run-request": {
        "from": _validate_label,
        "class": _validate_class,
        "expected_duration_minutes": _validate_expected_duration_minutes,
        "requested_at": _validate_utc_timestamp,
    },
    "heavy-run-grant": {
        "to": _validate_label,
        "granted_at": _validate_utc_timestamp,
        "grant_ttl_minutes": _validate_grant_ttl_minutes,
        "hold_others": _validate_fixed_true,
    },
    "heavy-run-hold-ack": {
        "from": _validate_label,
        "holding_since": _validate_utc_timestamp,
    },
    "heavy-run-done": {
        "from": _validate_label,
        "finished_at": _validate_utc_timestamp,
        "includes_background": _validate_fixed_true,
    },
}


# ---------------------------------------------------------------------------
# validate() -- the one public entry point every caller (CLI, future harness
# integration, future coordination-file reader) is meant to use.
# ---------------------------------------------------------------------------


def validate(message) -> tuple:
    """Validate one heavy-run coordination message against spec s2.3.

    Returns `(ok, errors)`. `ok` is `True` iff `errors` is empty. Every entry in `errors` is a
    human-readable string that names the offending field (so a caller can `"field_name" in e`
    to check for a specific defect, as this module's own test suite does throughout).

    An unrecognized (or missing, or non-string) `type` rejects the WHOLE message immediately,
    with exactly one error -- it never attempts to guess a schema and partially validate
    fields against it (spec s2.3: "never partially trusted, never coerced"). Once a
    recognized type is established, EVERY defect across the whole message is collected and
    reported together (missing required fields, invalid field values, AND unexpected extra
    fields), so a caller debugging a malformed message sees every problem at once.
    """
    if not isinstance(message, dict):
        return False, [
            f"message must be a JSON object (mapping); got {type(message).__name__}"
        ]

    if "type" not in message:
        return False, ["missing required field 'type'"]

    msg_type = message["type"]
    if not isinstance(msg_type, str) or msg_type not in MESSAGE_TYPES:
        return False, [
            f"unrecognized message 'type' {_truncate_for_display(msg_type)} "
            f"(expected one of {sorted(MESSAGE_TYPES)})"
        ]

    schema = _SCHEMAS[msg_type]
    allowed_fields = set(schema.keys()) | {"type"}

    errors = []

    # SEC-HEAVYRUNMSG-9.13.0-P2-002: both the per-key echo (via _truncate_for_display) and the
    # NUMBER of unexpected-field errors listed are bounded -- a message carrying many junk keys
    # gets one summary line for the remainder instead of one unbounded error per key.
    unexpected_keys = [key for key in message.keys() if key not in allowed_fields]
    for key in unexpected_keys[:_MAX_UNEXPECTED_FIELDS_LISTED]:
        errors.append(
            f"unexpected field {_truncate_for_display(key)} is not permitted "
            f"on a {msg_type!r} message"
        )
    if len(unexpected_keys) > _MAX_UNEXPECTED_FIELDS_LISTED:
        remaining = len(unexpected_keys) - _MAX_UNEXPECTED_FIELDS_LISTED
        errors.append(f"... and {remaining} more unexpected field(s) not shown")

    for field_name, validator in schema.items():
        if field_name not in message:
            errors.append(f"missing required field '{field_name}'")
            continue
        if not validator(message[field_name]):
            errors.append(
                f"field '{field_name}' has an invalid value: "
                f"{_truncate_for_display(message[field_name])}"
            )

    return (len(errors) == 0), errors


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

EXIT_VALID = 0
EXIT_INVALID = 1
EXIT_USAGE_ERROR = 64  # sysexits.h EX_USAGE convention, matching resource_gate.py.


class _UsageErrorArgumentParser(argparse.ArgumentParser):
    """An argparse-level parse failure exits with `EXIT_USAGE_ERROR`, matching
    `resource_gate.py`'s own `_UsageErrorArgumentParser` -- keeps 0/1 reserved for real
    validation outcomes, never a mis-invocation."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE_ERROR, f"{self.prog}: error: {message}\n")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = _UsageErrorArgumentParser(
        prog="heavy_run_message.py",
        description=(
            "Harness-agnostic schema validator for the four multi-install heavy-run "
            "coordination message shapes (spec s2.3: heavy-run-request, heavy-run-grant, "
            "heavy-run-hold-ack, heavy-run-done). Reads one JSON message from --file or "
            "stdin, validates it, and reports the result. Note: a heavy-run-grant's "
            "'hold_others' field is always the coordinator's own REQUEST that other "
            "opted-in installs hold their own heavy runs for now, a courtesy ask each "
            "peer decides on for itself; this validator only checks the message's SHAPE, "
            "never enforces compliance with it."
        ),
    )
    parser.add_argument(
        "--file",
        default=None,
        help="path to a JSON file containing one message (default: read from stdin)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit a machine-readable JSON payload instead of the human-readable summary",
    )
    return parser


def _size_bound_error(length: int) -> Optional[str]:
    """SEC-HEAVYRUNMSG-9.13.0-P3-001: return a bounded error message if `length` (bytes for
    --file, characters for stdin -- see MAX_INPUT_BYTES's docstring) exceeds MAX_INPUT_BYTES,
    else None. Checked BEFORE json.loads ever runs."""
    if length > MAX_INPUT_BYTES:
        return f"input exceeds maximum size of {MAX_INPUT_BYTES} bytes"
    return None


def _parse_and_validate(text: str) -> tuple:
    """Parse `text` as JSON and validate it. Returns `(ok, errors, message)`; `message` is the
    parsed JSON value on success (needed by main()'s human-readable VALID line) or `None` if
    parsing itself failed.

    SEC-HEAVYRUNMSG-9.13.0-P2-001: a deeply, adversarially nested but perfectly well-formed
    balanced-bracket JSON structure raises `RecursionError` from CPython's json decoder, not
    `json.JSONDecodeError` -- this is caught here and treated as a structurally unacceptable
    message (a controlled EXIT_INVALID outcome with a short, bounded message), never an
    uncaught crash, matching Megumi's Tier 2 review recommendation for this finding."""
    try:
        message = json.loads(text)
    except json.JSONDecodeError as exc:
        return False, [f"input is not valid JSON: {exc}"], None
    except RecursionError:
        return False, ["input is nested too deeply to parse as JSON"], None
    ok, errors = validate(message)
    return ok, errors, message


def main(argv: Optional[list] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    # SEC-HEAVYRUNMSG-9.13.0-P2-001: `open(..., encoding="utf-8")` in text mode does not raise
    # at open time on bad content -- decoding happens lazily inside `.read()`, and
    # UnicodeDecodeError is a ValueError subclass, NOT an OSError subclass, so it slipped past
    # `except OSError` entirely (and the stdin path had no exception handling around its own
    # read at all). Both paths are now read as raw bytes/bounded text first, with an explicit,
    # controlled EXIT_USAGE_ERROR for undecodable content -- a caller-supplied bad input SOURCE,
    # the same class as a missing/unreadable file -- distinct from EXIT_INVALID, reserved for a
    # well-formed-but-structurally-unacceptable MESSAGE (malformed JSON, too-deep nesting, an
    # oversized payload).
    if args.file is not None:
        try:
            with open(args.file, "rb") as fh:
                raw_bytes = fh.read(MAX_INPUT_BYTES + 1)
        except OSError as exc:
            print(f"error: could not read --file {args.file!r}: {exc}", file=sys.stderr)
            return EXIT_USAGE_ERROR
        size_error = _size_bound_error(len(raw_bytes))
        if size_error is not None:
            ok, errors, message = False, [size_error], None
        else:
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                print(
                    f"error: --file {args.file!r} is not valid UTF-8: {exc}",
                    file=sys.stderr,
                )
                return EXIT_USAGE_ERROR
            ok, errors, message = _parse_and_validate(text)
    else:
        try:
            text = sys.stdin.read(MAX_INPUT_BYTES + 1)
        except UnicodeDecodeError as exc:
            print(f"error: stdin is not valid UTF-8: {exc}", file=sys.stderr)
            return EXIT_USAGE_ERROR
        size_error = _size_bound_error(len(text))
        if size_error is not None:
            ok, errors, message = False, [size_error], None
        else:
            ok, errors, message = _parse_and_validate(text)

    payload = {"valid": ok, "errors": errors}

    if args.json:
        print(json.dumps(payload))
    elif ok:
        msg_type = message.get("type") if isinstance(message, dict) else None
        print(f"VALID: {msg_type!r} message passed schema validation")
    else:
        print("INVALID:")
        for error in errors:
            print(f"  - {error}")

    return EXIT_VALID if ok else EXIT_INVALID


if __name__ == "__main__":
    sys.exit(main())
