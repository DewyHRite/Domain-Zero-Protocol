"""cortex_ui.session_limits -- the Cortex UI sign-in time limits and their
`protocol.config.yaml` settings (ISS-UISESSIONTIMES-9.13.1-P2-001, owner
approved 2026-12-22).

A stdlib-only leaf, like `cortex_ui.bootstrap_ttl`, so `cortex_ui.service.auth`
and `cortex_ui.service.app` can both import it without an import cycle.

Five settings under `cortex_ui:`, all in seconds, with default and allowed range:

  session_idle_timeout_seconds    7200   [300, 43200]
      Signed out after this long with no activity. Below 5 minutes a reader
      is signed out mid-page.
  session_warning_seconds         1800   [60, 3600]
      How long before idle sign-out the warning appears. The page asks the
      service every 30 s, so 60 s is the shortest warning it cannot miss.
  session_final_warning_seconds    120   [30, 600]
      The last, spoken warning. 30 s is one poll, the least a person can act on.
  session_reauth_window_seconds  43200   [60, 43200]
      After a session expires, how long the same page accepts the password to
      sign back in. Capped at 12 h, as it widens what a stale cookie is worth.
  session_max_lifetime_seconds   43200   [900, 43200]
      Longest a session lasts however busy it is. Never above 12 h.

A bad or conflicting setting never loosens what an owner tightened. A missing
setting keeps its default wherever that fits with the ones that are set.

  1. A value inside its range is used.
  2. Idle, sign-back-in window and longest session: a finite number below the
     minimum (0 and negatives included) becomes the minimum. Above the
     maximum, not finite, or not a number: the default. (A ruling, ISS-
     UISESSIONTIMES-9.13.1-P2-001: the default sign-back-in window would be
     looser than a too-small value asked for, so "too small" is not "unset".)
  3. Warning and final warning: anything invalid or out of range is unset.
  4. Idle is reduced to the longest session if it exceeds it. The longest
     session is never raised to fit.
  5. Warning: a set value below idle is kept; otherwise 1800 if that is below
     idle, else idle / 4.
  6. Final warning: at least 30 s (one status poll) shorter than the warning,
     so the first notice cannot be skipped. A set value that fits is kept;
     otherwise 120 if that fits, else warning / 2.

So final warning <= warning - 30, and warning < idle <= longest session.

A key that is absent is silent. A value that is replaced, and an idle limit
that is reduced, is warned about on stderr. Nothing here ever raises.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any

__all__ = ["SessionLimits", "DEFAULT_SESSION_LIMITS", "resolve_session_limits"]


@dataclass(frozen=True)
class SessionLimits:
    idle_timeout_seconds: float = 2 * 60 * 60.0
    warning_seconds: float = 30 * 60.0
    final_warning_seconds: float = 2 * 60.0
    reauth_window_seconds: float = 12 * 60 * 60.0
    max_lifetime_seconds: float = 12 * 60 * 60.0


DEFAULT_SESSION_LIMITS = SessionLimits()

# field name -> (minimum, maximum); the config key is "session_" + field name.
_BOUNDS = {
    "idle_timeout_seconds": (300.0, 43200.0),
    "warning_seconds": (60.0, 3600.0),
    "final_warning_seconds": (30.0, 600.0),
    "reauth_window_seconds": (60.0, 43200.0),
    "max_lifetime_seconds": (900.0, 43200.0),
}


def _warn(stderr: Any, message: str) -> None:
    """A warning that cannot be written must not turn a fallback into a crash."""
    try:
        print(f"[cortex-ui] WARNING: {message}", file=stderr if stderr is not None else sys.stderr)
    except Exception:
        pass


# These fall back to their minimum when set too low; the warnings become unset.
_CLAMPED = ("idle_timeout_seconds", "reauth_window_seconds", "max_lifetime_seconds")


def _read(section: "dict[str, Any]", field: str, stderr: Any) -> "float | None":
    """The usable value of one setting. `None` means an unset warning time."""
    clamped = field in _CLAMPED
    default = getattr(DEFAULT_SESSION_LIMITS, field) if clamped else None
    key = f"session_{field}"
    if key not in section:
        return default
    raw = section[key]
    low, high = _BOUNDS[field]
    # The range tests use the raw number: a huge int cannot be made a float.
    number = isinstance(raw, (int, float)) and not isinstance(raw, bool)
    if number and low <= raw <= high:  # False for NaN and both infinities
        return float(raw)
    try:
        shown = repr(raw)[:40]
    except Exception:
        shown = "<unprintable>"
    if clamped and number and raw < low and raw != float("-inf"):
        used, outcome = low, f"using the minimum {low:g}s"
    elif clamped:
        used, outcome = default, f"using the default {default:g}s"
    else:
        used, outcome = None, "ignoring it"
    _warn(stderr, f"cortex_ui.{key} value {shown} is not a number from {low:g} to {high:g}; {outcome}.")
    return used


# The page asks for status this often; the first notice must span one ask.
_POLL_SECONDS = 30.0


def _fit(value: "float | None", fits: "Any", fallback: float, key: str, needs: str, stderr: Any) -> float:
    """A set warning time is kept only if `fits` accepts it."""
    if value is not None and fits(value):
        return value
    if value is not None:
        _warn(stderr, f"cortex_ui.{key} value {value:g}s is not {needs}; using {fallback:g}s.")
    return fallback


def resolve_session_limits(config: "dict[str, Any] | None", *, stderr: Any = None) -> SessionLimits:
    """Resolves the five limits from an already-parsed config dict (the same
    `config["cortex_ui"]` shape the launcher reads). Never raises."""
    try:
        section = config.get("cortex_ui") if isinstance(config, dict) else None
    except Exception:
        section = None
    if section is None:
        return DEFAULT_SESSION_LIMITS
    if not isinstance(section, dict):
        _warn(stderr, "the cortex_ui section is not a mapping; every session limit takes its default.")
        return DEFAULT_SESSION_LIMITS

    values = {field: _read(section, field, stderr) for field in _BOUNDS}
    longest = values["max_lifetime_seconds"]
    idle = values["idle_timeout_seconds"]
    if idle > longest:
        _warn(stderr, f"cortex_ui idle limit reduced from {idle:g}s to the longest session, {longest:g}s.")
        idle = longest
    defaults = DEFAULT_SESSION_LIMITS
    warning = _fit(
        values["warning_seconds"], lambda v: v < idle,
        defaults.warning_seconds if defaults.warning_seconds < idle else idle / 4,
        "session_warning_seconds", f"below {idle:g}s", stderr,
    )
    latest = warning - _POLL_SECONDS
    final = _fit(
        values["final_warning_seconds"], lambda v: v <= latest,
        defaults.final_warning_seconds if defaults.final_warning_seconds <= latest else warning / 2,
        "session_final_warning_seconds", f"at most {latest:g}s", stderr,
    )
    return SessionLimits(
        idle_timeout_seconds=idle,
        warning_seconds=warning,
        final_warning_seconds=final,
        reauth_window_seconds=values["reauth_window_seconds"],
        max_lifetime_seconds=longest,
    )
