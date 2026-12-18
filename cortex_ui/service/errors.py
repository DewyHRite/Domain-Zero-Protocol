"""cortex_ui.service.errors -- stable error taxonomy (governing Sec11.2).

Task UI-04 (v9.13.0, Phase 1): defined now, ahead of the rest of increment
4 (Phase 3's `cortex_ui/service/` HTTP shell), so facade functions can
raise/return these typed errors from Phase 1 onward rather than inventing
ad hoc errors that Phase 3 would otherwise have to retrofit.

The taxonomy is CLOSED at exactly 20 codes, transcribed VERBATIM from the
governing spec's Sec11.2 list, in that section's own order
(docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12
-design.md, "11.2 Stable error taxonomy"). `tests/cortex_ui
/test_error_taxonomy.py` asserts the count exactly -- an ad-hoc 21st code
fails loudly and forces a governing-spec conversation instead of silent
taxonomy drift (per the task brief). The SIEM design's own
`error_detail_code` sub-enum (SEC-SIEM-9.13.0-003, Phase-2.6 track) is a
closed enum layered ON TOP of this taxonomy -- it does not modify Sec11.2
and is out of scope here.

`ErrorCode` is a `str, Enum` so it JSON-serializes as its bare stable
string wire value -- Phase 3's HTTP mapping (task UI-24) consumes this
directly. `CortexUIError` is the single shared exception carrier: one
class parameterized by a required `ErrorCode` member, not 20 separate
exception subclasses, matching "stable error taxonomy MODULE" (singular,
shared) as scoped by the task brief.
"""
from __future__ import annotations

import enum


@enum.unique
class ErrorCode(str, enum.Enum):
    """Governing Sec11.2's 20 stable error codes, verbatim, in the spec's
    own order. `@enum.unique` makes value-aliasing a class-definition-time
    ValueError -- "every code maps to exactly one stable string" is
    enforced at import time, not just by test assertion."""

    AUTHENTICATION_REQUIRED = "authentication_required"
    AUTHENTICATION_FAILED = "authentication_failed"
    SESSION_EXPIRED = "session_expired"
    CSRF_REJECTED = "csrf_rejected"
    CAPABILITY_DENIED = "capability_denied"
    STEP_UP_REQUIRED = "step_up_required"
    VALIDATION_FAILED = "validation_failed"
    RESOURCE_NOT_FOUND = "resource_not_found"
    REVISION_CONFLICT = "revision_conflict"
    OPERATION_CONFLICT = "operation_conflict"
    CORTEX_UNAVAILABLE = "cortex_unavailable"
    CORTEX_LOCKED = "cortex_locked"
    CORTEX_DEGRADED = "cortex_degraded"
    MIRROR_PENDING = "mirror_pending"
    JOB_NOT_CANCELLABLE = "job_not_cancellable"
    BACKUP_REQUIRED = "backup_required"
    LEGAL_ACCEPTANCE_REQUIRED = "legal_acceptance_required"
    THEME_REJECTED = "theme_rejected"
    RATE_LIMITED = "rate_limited"
    INTERNAL_FAILURE = "internal_failure"


# Ergonomic single-source tuple export, mirroring the facade package's own
# `MODULES` manifest convention (cortex_ui/facade/__init__.py). Always
# derived FROM the enum -- never hand-maintained separately, so it cannot
# drift from it.
CODES: tuple[str, ...] = tuple(member.value for member in ErrorCode)


class CortexUIError(Exception):
    """The shared typed-exception carrier for the Sec11.2 taxonomy.

    Every facade/service error path that needs to signal a stable,
    UI-mappable failure raises `CortexUIError(ErrorCode.SOME_CODE, ...)`
    rather than an ad hoc built-in exception. `code` MUST be a real
    `ErrorCode` member -- passing a bare string (even a valid-looking one)
    is rejected, so the closed taxonomy cannot be silently bypassed by a
    typo'd literal at a call site.

    `detail` is optional, local-diagnostic-only free text (never shown to
    the browser verbatim -- Phase 3's API layer maps `code` to a reviewed
    user message per governing Sec11.2's "The UI maps every code to a
    reviewed user message"). `correlation_id` threading is Phase 3's
    concern (governing Sec11.1); this task defines the taxonomy, not the
    HTTP envelope.
    """

    def __init__(self, code: ErrorCode, detail: str = "", *, reason: str = "") -> None:
        if not isinstance(code, ErrorCode):
            raise TypeError(
                f"CortexUIError requires a real ErrorCode member, got "
                f"{code!r} ({type(code).__name__}) -- the taxonomy is "
                "closed at 20 codes and must not be bypassed with a bare "
                "string literal"
            )
        self.code = code
        self.detail = detail
        # AMD10-102a1 round 1: an OPTIONAL stable, non-leaking sub-reason (a key of
        # `cortex_ui.service.api.ERROR_REASON_MESSAGE`, e.g. "insufficient_disk_space"). Unlike `detail` it IS
        # emitted in the response body, because the owner needs to know WHY (a full disk is fixable by the
        # owner); it never carries a path, a number or a secret-shaped value.
        self.reason = reason
        message = code.value if not detail else f"{code.value}: {detail}"
        super().__init__(message)

    def __repr__(self) -> str:  # pragma: no cover - debug convenience only
        return f"CortexUIError({self.code!r}, detail={self.detail!r})"
