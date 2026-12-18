"""cortex_ui.service.schemas -- shared Pydantic base models (task UI-24,
v9.13.0 Phase 3 close, governing Sec11.1).

Governing Sec11.1: "Request bodies reject unknown fields for
security-sensitive operations." This package supplies the two base classes
every future Phase-4+ request/response schema subclasses, so the
unknown-field decision is made ONCE, reviewed ONCE, and is structurally
impossible to get wrong per-route by simply forgetting a `model_config`
line:

  - `StrictModel` -- `extra="forbid"`. The default choice, and the one
    every SECURITY-SENSITIVE request body (anything mutate/destructive/
    break_glass-classified, per `cortex_ui.service.authz`'s capability
    classes, or anything auth/session-adjacent) MUST subclass. An unknown
    field is a Pydantic `ValidationError` at the model boundary -- never
    silently dropped, never silently accepted and ignored.

  - `LenientModel` -- `extra="ignore"`. Reserved for the narrow case of a
    genuinely non-security-sensitive, purely informational/read-shaping
    body where forward-compatible client drift (an older/newer frontend
    build sending one extra advisory field) is preferable to a hard
    rejection. Existing only so the "security-sensitive operations"
    qualifier in Sec11.1's own wording is a real, exercised choice, not an
    unstated default that happens to apply everywhere.

Also carries `ErrorEnvelope`/`ErrorDetail` -- read-only contract-test
schemas that mirror `cortex_ui.service.app`'s real `CortexUIError` JSON
wire shape (`{"error": {"code": ...}}`) and `http_security.py`'s CSRF
rejection envelope, letting a test validate the real HTTP response body
against a schema instead of a hand-rolled dict-equality check. These are
NOT used to construct outgoing responses (both existing handlers build
their own `JSONResponse` directly, unchanged by this task) -- they exist
purely as a machine-checked description of the contract those two
independent code paths already, deliberately, agree on (see
`tests/cortex_ui/test_http_security.py::TestRejectionEnvelopeConsistency`).

No route in this codebase constructs one of these schemas yet -- Phase 4's
business routes are the first real consumers, matching this task's own
"schema scaffold, no business routes" scope boundary (plan Sec2, task
UI-24 row: "Phase-close Megumi review covers the whole backend surface
built in Phases 1-3").
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict

__all__ = [
    "StrictModel",
    "LenientModel",
    "ErrorDetail",
    "ErrorEnvelope",
]


class StrictModel(BaseModel):
    """Unknown-field rejection for security-sensitive request/response
    bodies (governing Sec11.1). Every Phase-4+ schema for a `mutate`/
    `destructive`/`break_glass`-classified route, and every auth/session-
    adjacent body, subclasses this -- never `pydantic.BaseModel` directly.
    """

    model_config = ConfigDict(extra="forbid")


class LenientModel(BaseModel):
    """`extra="ignore"` -- reserved for genuinely non-security-sensitive,
    read-shaping bodies only. See module docstring for the full rationale;
    do not reach for this as a default."""

    model_config = ConfigDict(extra="ignore")


class ErrorDetail(StrictModel):
    """Mirrors the exact `{"code": ...}` shape both `cortex_ui.service.
    app._cortex_ui_error_handler` and `cortex_ui.service.http_security.
    _reject()` already independently produce. `code` is deliberately typed
    `str` here (not the `ErrorCode` enum) -- this schema validates a JSON
    WIRE payload (already-serialized strings), not an in-process Python
    object."""

    code: str


class ErrorEnvelope(StrictModel):
    """The full error-response envelope: `{"error": {"code": ...}}`."""

    error: ErrorDetail
