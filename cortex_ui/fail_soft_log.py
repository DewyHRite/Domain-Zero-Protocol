"""cortex_ui.fail_soft_log -- a single, minimal, stdlib-only leaf module
(SEC-OWNERPWRESETNOTICE-9.13.0-P2-002, v9.13.0, train row AMD10-56
remediation) providing best-effort static warnings, chiefly a stderr line
naming ONLY an exception's TYPE, for fail-soft code paths that must never
raise and must never log anything else.

WHY THIS MODULE EXISTS: `cortex_ui.service.auth` carries an absolute,
test-enforced prohibition on ANY `print(` or `logging.` call anywhere in its
own source (`tests/cortex_ui/test_auth.py::TestSecretRedaction::
test_no_print_or_logging_calls_in_module`) -- that module handles raw
password strings directly on every request, and the guard exists precisely
so no future edit to it can ever accidentally print one. Discovered directly
while implementing `SEC-OWNERPWRESETNOTICE-9.13.0-P2-002` (Megumi's finding
that `_password_reset_notice_verdict()`'s fail-soft `except Exception` block
was completely silent, unlike `cortex_ui.launcher.
_emit_owner_password_reset_event()`'s own "best-effort stderr WARNING"
sibling precedent): a literal `print(...)` inline in `auth.py` is
structurally forbidden by that module's own test suite, not merely
discouraged by convention.

WHY A NEW LEAF MODULE, NOT A DIRECT IMPORT OF `cortex_ui.launcher`: `auth.py`
's own "BOOTSTRAP TOKEN OWNERSHIP SPLIT" / "BOOTSTRAP TTL SOURCE" docstring
notes already document the `launcher.py -> service.app -> auth.py` import
chain, which makes a direct `auth.py -> launcher.py` import impossible (it
would close a cycle). `cortex_ui.bootstrap_ttl` is that exact class of
problem's already-shipped solution: a third, shared, stdlib-only leaf module
neither importer needs to import the other for. This module follows the
identical precedent for a second, unrelated shared concern (a print
helper, not a shared constant) -- kept as its OWN file rather than folded
into `bootstrap_ttl.py` because the two concerns (a TTL value vs. a logging
primitive) have nothing to do with each other; conflating them would make a
future reader of either file wonder why the other concern lives there.

SAFETY BY CONSTRUCTION, NOT BY DISCIPLINE: `log_fail_soft_exception_type()`
below accepts only a short, STATIC (caller-authored, never request-derived)
`label` string and an exception object, and reads ONLY `type(exc).__name__`
off it -- never `str(exc)`, never `exc.args`, never any other attribute.
A caller cannot make this function print secret-shaped data even by
accident: there is no code path through which a password, session id, or
any other request value could reach the `print()` call inside it, because
this function's own body never inspects the exception for anything beyond
its type name."""
from __future__ import annotations

import sys


def log_static_warning(label: str) -> None:
    """Writes one best-effort stderr line holding only `label`, a STATIC,
    caller-authored string (never request-derived). Never raises."""
    try:
        print(f"[cortex-ui] WARNING: {label}", file=sys.stderr)
    except Exception:
        pass


def log_fail_soft_exception_type(label: str, exc: BaseException) -> None:
    """Writes exactly one best-effort line to stderr: `label` plus
    `type(exc).__name__` ONLY -- mirrors `cortex_ui.launcher.
    _emit_owner_password_reset_event()`'s own "best-effort audit hook --
    never fatal" precedent. Never raises: a logging failure must never turn
    an already-fail-soft caller's path into a crash."""
    try:
        print(f"[cortex-ui] WARNING: {label} ({type(exc).__name__})", file=sys.stderr)
    except Exception:
        pass
