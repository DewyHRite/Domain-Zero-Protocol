"""cortex_ui.bootstrap_ttl -- single source of truth for the Cortex UI
bootstrap-token time-to-live (ISS-BOOTSTRAPTTL-9.13.0-001, USER decision D10,
2026-08-23).

BACKGROUND: prior to this module, the bootstrap-token TTL was a hard-coded
`120` (seconds) literal duplicated verbatim in TWO places -- `cortex_ui.
launcher.BOOTSTRAP_TOKEN_TTL_SECONDS` and `cortex_ui.service.auth.
DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS` -- with no `protocol.config.yaml` knob
at all. `auth.py`'s own module docstring explained the duplication as
deliberate: importing `launcher.py` from `auth.py` would close a
`launcher -> app -> auth -> launcher` cycle (`launcher.py` imports `cortex_ui.
service.app`, which `auth.py` is imported BY). That cycle constraint is real
and is NOT removed by this module -- what changes is that BOTH call sites now
import the value from THIS leaf module instead of from each other. This file
imports nothing from `cortex_ui.launcher`, `cortex_ui.service.app`, or
`cortex_ui.service.auth` (stdlib only), so it can be imported by both without
closing any cycle.

GOVERNING SPEC (`docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.1, "Bootstrap token and owner login"): "Every
launch creates a cryptographically random, single-use bootstrap token with a
short expiration." Sec6.1 mandates single-use + "short" expiration; it names
NO specific number. The `120`-second literal was therefore never a spec
requirement -- it was an implementation choice, and (per the USER-reported
defect this module fixes) too short a default in practice: a user who does
not switch to the newly-opened browser tab within 120s of launch had to
relaunch the whole service.

USER DECISION D10 (2026-08-23, binding): the TTL becomes CONFIGURABLE via
`protocol.config.yaml`'s `cortex_ui.bootstrap_token_ttl_seconds` key, default
`1800` (30 minutes) -- unchanged from the spec's "short expiration" intent
(still single-use, still far shorter than a session's own 12-hour absolute
timeout, `cortex_ui.service.auth.SESSION_ABSOLUTE_TIMEOUT_SECONDS`) but long
enough that a user does not have to have their browser tab focused within two
minutes of running the launcher. Bounds are USER decision D10's own choice
(not a spec citation, since Sec6.1 fixes no number): a 60-second FLOOR (a
token materially shorter than that defeats the "long enough to actually open
a browser and click through" purpose this fix exists for) and an 86400-second
(24-hour) CEILING (longer than that starts to erode "short expiration" as a
meaningful security property at all, and exceeds the session absolute
timeout above it by a wide margin regardless).

FAIL-CLOSED CONTRACT (USER decision D10, binding): any config value that is
missing is the normal, silent default path (this is not a failure). Any
config value that IS PRESENT but non-numeric, `None`, a `bool`, NaN/infinite,
or outside `[MIN_BOOTSTRAP_TOKEN_TTL_SECONDS, MAX_BOOTSTRAP_TOKEN_TTL_SECONDS]`
falls back to `DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS` with a VISIBLE warning
(`stderr`, matching this codebase's `[cortex-ui] WARNING: ...` convention
used throughout `cortex_ui.launcher`) -- never a crash, and never a silent
acceptance of a nonsensical value (a `0`/negative TTL would make the token
expire before it could ever be used; a huge value would silently widen the
single-use token's live window far past the "short expiration" spec
requirement). `resolve_bootstrap_token_ttl_seconds()` is called from
`cortex_ui.launcher.run_launcher()`, itself reached from BOTH the foreground
`python dzp.py cortex-ui` path and the fail-soft `/session start` autolaunch
path (`session_start_autolaunch()` -> a detached child re-running `main()`)
-- it must therefore NEVER raise, so a malformed config value degrades this
one feature rather than blocking session start entirely (the same
fail-soft-by-construction posture `cortex_ui.launcher`'s own module docstring
establishes for everything else in that module).
"""
from __future__ import annotations

import math
import sys
from typing import Any

__all__ = [
    "DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS",
    "MIN_BOOTSTRAP_TOKEN_TTL_SECONDS",
    "MAX_BOOTSTRAP_TOKEN_TTL_SECONDS",
    "resolve_bootstrap_token_ttl_seconds",
]

# USER decision D10 (2026-08-23): 1800s (30 minutes), replacing the prior
# hard-coded 120s. See module docstring for the full rationale.
DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS = 1800.0

# USER decision D10 bounds (not a spec-mandated number -- governing Sec6.1
# names no specific value, only "short expiration"). See module docstring.
MIN_BOOTSTRAP_TOKEN_TTL_SECONDS = 60.0
MAX_BOOTSTRAP_TOKEN_TTL_SECONDS = 86400.0

_CONFIG_KEY = "bootstrap_token_ttl_seconds"
_MISSING = object()


def _warn(stderr: Any, detail: str) -> None:
    """Best-effort visible warning -- a failure to WRITE the warning itself
    (e.g. a caller-injected `stderr` stand-in that raises) must never turn a
    graceful fallback into a crash; this mirrors `cortex_ui.launcher`'s own
    `contextlib.suppress(Exception)` posture around every other
    best-effort side effect in that module."""
    try:
        print(
            f"[cortex-ui] WARNING: cortex_ui.bootstrap_token_ttl_seconds {detail}; "
            f"falling back to the default {DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS:g}s.",
            file=stderr,
        )
    except Exception:
        pass


def _coerce_to_finite_float(raw: Any) -> "float | None":
    """Returns a finite `float` for a genuinely numeric (or numeric-string)
    `raw` value, or `None` for anything that is not one. `bool` is
    explicitly rejected even though Python's `bool` is an `int` subclass --
    a YAML `true`/`false` is never a meaningful TTL, and silently accepting
    it (as `1.0`/`0.0` seconds) would just be a confusing way to hit the
    floor-rejection path with the wrong warning message."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return value


def resolve_bootstrap_token_ttl_seconds(
    config: "dict[str, Any] | None", *, stderr: Any = sys.stderr
) -> float:
    """Pure(-ish, modulo the best-effort warning print) resolution of the
    bootstrap-token TTL from an already-parsed `protocol.config.yaml` dict
    (the same shape `cortex_ui.launcher.plan_session_start_action()` and
    `main()`'s port-resolution already read: `config["cortex_ui"][...]`).
    Never raises -- see module docstring's FAIL-CLOSED CONTRACT.

    Resolution order:
      1. `config` (or its `cortex_ui` section) missing/malformed/not a dict,
         or the `bootstrap_token_ttl_seconds` key simply absent -> the
         default, SILENTLY (this is the expected, most common path -- most
         installs never set this key).
      2. Key present but not coercible to a finite, non-bool number -> the
         default, with a visible warning.
      3. Key present, numeric, but outside
         `[MIN_BOOTSTRAP_TOKEN_TTL_SECONDS, MAX_BOOTSTRAP_TOKEN_TTL_SECONDS]`
         -> the default, with a visible warning.
      4. Key present, numeric, in bounds -> that value, verbatim (as a
         `float`).
    """
    try:
        cfg = config.get("cortex_ui") if isinstance(config, dict) else None
    except Exception:
        cfg = None
    if not isinstance(cfg, dict):
        return DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS

    raw = cfg.get(_CONFIG_KEY, _MISSING)
    if raw is _MISSING:
        return DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS

    value = _coerce_to_finite_float(raw)
    if value is None:
        _warn(stderr, f"value {raw!r} is not a valid number")
        return DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS

    if not (MIN_BOOTSTRAP_TOKEN_TTL_SECONDS <= value <= MAX_BOOTSTRAP_TOKEN_TTL_SECONDS):
        _warn(
            stderr,
            f"value {value:g}s is outside the allowed "
            f"[{MIN_BOOTSTRAP_TOKEN_TTL_SECONDS:g}, {MAX_BOOTSTRAP_TOKEN_TTL_SECONDS:g}] second range",
        )
        return DEFAULT_BOOTSTRAP_TOKEN_TTL_SECONDS

    return value
