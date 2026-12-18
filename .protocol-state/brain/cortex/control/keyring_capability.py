"""Keyring/headless capability model (v9.13.0 UI-21, Phase 3 -- governing spec
`docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
§18.3, 2026-08-09 engineering plan UI-21 row).

Typed six-state capability model for the OS keyring / OS Secret Service, plus
a documented headless (no keyring) fallback: an explicit terminal-configured
key source backed by an owner-protected file reference or process
environment variable (§18.3's own words), so headless Linux never silently
downgrades to a weaker path -- it uses a DIFFERENT, explicitly documented
path instead, never a quiet "no pepper" degradation invented ad hoc.

States (§18.3, verbatim): `available`, `locked`, `denied`, `unavailable`,
`misconfigured`, `entry_missing`. "Broad exception-to-missing-key conversion
is not acceptable" -- every classifier in this module treats an
UNENUMERATED exception as `misconfigured` by default (fail loud into the
least-trusted bucket), never silently as `entry_missing` or `unavailable`
(the two most benign-looking buckets, and therefore the two a lazy catch-all
would be most tempted to default into).

RELATIONSHIP TO owner_identity.py (UI-06): this is a SIBLING module, not an
extension of owner_identity.py. UI-06 already carries 400+ lines of
security-critical Argon2id CRUD/enrollment-state-machine reasoning; the
concerns here (platform/D-Bus preflight, headless key-source resolution,
capability-state classification) are orthogonal -- UI-06 asks "is this
password correct," this module asks "can I even reach a keyring right now,
and if not, what's the documented alternative." Mixing them would make
owner_identity.py harder to review as the credential-storage surface Megumi
already scrutinizes at Tier 3. This module reuses owner_identity.py's
ALREADY-MOCKED boundary (`cortex.crypto._keyring_get`/`_keyring_set`) for
its own generic functional probe rather than introducing a second, parallel
keyring entrypoint -- see `probe_keyring_functional()`.

DESKTOP-LINUX D-BUS/SECRET-SERVICE PREFLIGHT (§18.3: "Desktop Linux Secret
Service support receives a D-Bus/backend preflight before enrollment. The UI
explains the failed prerequisite without proposing an insecure downgrade."):
`linux_desktop_dbus_preflight()` never raises or catches the real
`secretstorage`/`jeepney` exception types directly in its own classification
logic. Instead, `_default_secretservice_connector()` -- the ONLY function in
this module that imports `secretstorage` -- translates that package's own
exception taxonomy into four small, MODULE-OWNED signal exceptions
(`_SecretServiceUnavailable`/`_SecretServiceLocked`/`_SecretServiceDenied`/
`_SecretServiceEntryMissing`, defined below). This means the classification
logic (`_classify_secretstorage_exception`) can be fully unit-tested via an
INJECTED connector raising these same signals, with zero dependency on
`secretstorage` being importable -- it is NOT installed on non-Linux
platforms (requirements-enc.txt pins `SecretStorage`/`jeepney` to
`sys_platform == "linux"` only), so a test suite that imported the real
package directly could never run on this project's Windows/macOS dev
machines or CI lanes. Real D-Bus session-bus exercise remains the increment-1
Linux desktop CI lane's job (governing §18.5: "Linux desktop and headless
capability cases are separate. Tests cannot install a fake desktop keyring
silently and then claim headless support.") -- this module's own test suite
never claims to BE that lane; it proves the CLASSIFICATION logic is correct
given whatever `secretstorage` would have raised.

HEADLESS TERMINAL-CONFIGURED KEY SOURCE (§18.3: "Supported headless Linux
uses an explicit terminal-configured key source backed by an owner-protected
file reference or process environment according to the documented threat
model. Secrets never enter brain.db, the preference mirror, diagnostics,
shell history guidance, URLs, or logs."): mirrors `crypto.resolve_key`'s
existing `file:<path>` / raw-base64 environment-variable convention (reuses
the SAME `crypto._decode_key_value` parser) rather than inventing a second
scheme -- `DZP_CORTEX_OWNER_KEYRING_KEY_SOURCE` is this module's OWN,
INDEPENDENT env var (never `DZP_CORTEX_KEY`, which is the unrelated Cortex
DATA-encryption key `crypto.resolve_key` already owns for a different secret
class). One parsing implementation, two independent env vars, no cross-talk
between the two secret classes.

SECRETS NEVER REACH LOGS: every function in this module that touches actual
key material (`resolve_headless_key_source`) returns it in-memory only and
never prints/logs it. This module makes ZERO `logging`/`print` calls of its
own -- stricter than `owner_identity.py`'s one static, content-free
fail-soft warning, because there is no fallback path here that needs to
announce itself (an unresolved headless key source is simply reported as a
typed capability state to the caller, not surfaced as a side-channel
warning).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Mapping

from .. import crypto as _crypto
from ..errors import CortexKeyUnavailableError

if TYPE_CHECKING:  # pragma: no cover - typing only
    pass

__all__ = [
    "KEYRING_CAPABILITY_STATES",
    "HEADLESS_KEY_SOURCE_ENV_VAR",
    "KeyringCapability",
    "linux_desktop_dbus_preflight",
    "probe_keyring_functional",
    "headless_key_source_capability",
    "resolve_headless_key_source",
    "detect_capability",
]

# ---------------------------------------------------------------------------
# Typed capability model
# ---------------------------------------------------------------------------

# Verbatim from governing spec §18.3.
KEYRING_CAPABILITY_STATES = (
    "available",
    "locked",
    "denied",
    "unavailable",
    "misconfigured",
    "entry_missing",
)


@dataclass(frozen=True)
class KeyringCapability:
    """One typed classification result. `detail` is ALWAYS a static or
    enum-derived string (exception class NAMES at most, never
    `str(exception)` or any interpolated secret/value content) -- see module
    docstring's secrets-never-reach-logs discipline, extended here to this
    return value itself (a caller might reasonably log/display `detail`)."""

    state: str
    backend: "str | None"
    detail: str

    def __post_init__(self) -> None:
        if self.state not in KEYRING_CAPABILITY_STATES:
            raise ValueError(f"unknown keyring capability state: {self.state!r}")


# ---------------------------------------------------------------------------
# Desktop-Linux D-Bus / Secret-Service preflight (§18.3)
# ---------------------------------------------------------------------------


class _SecretServiceUnavailable(Exception):
    """Module-owned signal: no Secret Service / D-Bus session reachable at
    all (package not installed, no session bus, service not running).
    RAISED ONLY by this module's own production connector translation layer
    -- never by `secretstorage` itself -- so classification can be tested
    without the real package installed. See module docstring."""


class _SecretServiceLocked(Exception):
    """Module-owned signal: a Secret Service backend was reached, but the
    relevant collection is locked."""


class _SecretServiceDenied(Exception):
    """Module-owned signal: D-Bus/Secret Service access was explicitly
    denied by policy."""


class _SecretServiceEntryMissing(Exception):
    """Module-owned signal: the backend is reachable, but the requested
    item/entry does not exist."""


def _default_secretservice_connector() -> object:
    """Real production connector for `linux_desktop_dbus_preflight`. The
    ONLY function in this module permitted to import `secretstorage`
    directly. Translates that package's own exception taxonomy into this
    module's small, OWN signal-exception set (above) -- see module
    docstring's DESKTOP-LINUX D-BUS/SECRET-SERVICE PREFLIGHT section for
    why this indirection exists. Any exception this function does not
    recognize is re-raised UNCHANGED (never swallowed), so
    `_classify_secretstorage_exception` still sees it and correctly buckets
    it as `misconfigured` -- this function's job is TRANSLATION of the
    known cases, not exhaustive classification.
    """
    try:
        import secretstorage
        import secretstorage.exceptions as _sse
    except ImportError as exc:
        raise _SecretServiceUnavailable(
            "secretstorage/jeepney backend is not installed"
        ) from exc

    try:
        bus = secretstorage.dbus_init()
        collection = secretstorage.get_default_collection(bus)
    except _sse.SecretServiceNotAvailableException as exc:
        raise _SecretServiceUnavailable("Secret Service is not running") from exc
    except _sse.LockedException as exc:
        raise _SecretServiceLocked("the default collection is locked") from exc
    except _sse.ItemNotFoundException as exc:
        raise _SecretServiceEntryMissing("requested entry not found") from exc
    except Exception as exc:
        exc_name = type(exc).__name__
        if "AccessDenied" in exc_name or "PermissionDenied" in exc_name:
            raise _SecretServiceDenied("D-Bus access denied") from exc
        raise  # unrecognized -- bubble up, classified as misconfigured by the caller
    return collection


def _classify_secretstorage_exception(exc: Exception, *, context: str) -> KeyringCapability:
    """Maps an exception raised by a `linux_desktop_dbus_preflight`
    connector (production or injected/test) to one of the six typed states.
    ONLY this module's own signal exceptions (above) and a bare `ImportError`
    are recognized as non-`misconfigured` outcomes -- everything else,
    including a real `secretstorage` exception type that somehow reached
    this function unTRANSLATED, is `misconfigured` (governing §18.3: "broad
    exception-to-missing-key conversion is not acceptable")."""
    if isinstance(exc, _SecretServiceUnavailable) or isinstance(exc, ImportError):
        return KeyringCapability(
            "unavailable", "secretstorage", f"Secret Service unavailable ({context})"
        )
    if isinstance(exc, _SecretServiceLocked):
        return KeyringCapability(
            "locked", "secretstorage", f"the default collection is locked ({context})"
        )
    if isinstance(exc, _SecretServiceDenied):
        return KeyringCapability(
            "denied", "secretstorage", f"D-Bus access denied ({context})"
        )
    if isinstance(exc, _SecretServiceEntryMissing):
        return KeyringCapability(
            "entry_missing", "secretstorage", f"requested entry not found ({context})"
        )
    return KeyringCapability(
        "misconfigured",
        "secretstorage",
        f"unexpected Secret Service failure: {type(exc).__name__} ({context})",
    )


def linux_desktop_dbus_preflight(
    *, connector: "Callable[[], object] | None" = None
) -> KeyringCapability:
    """§18.3: "Desktop Linux Secret Service support receives a D-Bus/backend
    preflight before enrollment. The UI explains the failed prerequisite
    without proposing an insecure downgrade." Intended caller: a future
    enrollment screen (UI-27) on a desktop-Linux target, run BEFORE
    `owner_identity.enroll()` -- never as a substitute for that module's own
    error handling once enrollment is genuinely underway.

    `connector` is injectable and REQUIRED for tests (ABSOLUTE TRAP GUARD:
    never touches the real D-Bus session bus in a test -- the same
    discipline `test_cortex_owner_identity.py`'s `_fake_keyring` fixture
    established for the OS keyring, extended here to the D-Bus transport).
    Production callers omit it and get `_default_secretservice_connector`.

    The connector is expected to return an object exposing `is_locked()`
    (matching `secretstorage.Collection`'s real interface) on success, or to
    raise one of this module's signal exceptions (or `ImportError`, or an
    unrecognized exception) on failure.
    """
    connect = connector or _default_secretservice_connector
    try:
        collection = connect()
    except Exception as exc:
        return _classify_secretstorage_exception(exc, context="connect")

    try:
        locked = collection.is_locked()  # type: ignore[attr-defined]
    except Exception as exc:
        return _classify_secretstorage_exception(exc, context="lock-state query")

    if locked:
        return KeyringCapability(
            "locked", "secretstorage", "the default Secret Service collection is locked"
        )
    return KeyringCapability(
        "available", "secretstorage", "Secret Service reachable and unlocked"
    )


# ---------------------------------------------------------------------------
# Generic cross-platform functional probe (Windows / macOS / non-preflighted
# Linux) -- reuses the SAME cortex.crypto._keyring_get/_keyring_set boundary
# owner_identity.py's pepper machinery already calls.
# ---------------------------------------------------------------------------

_PROBE_ACCOUNT_PREFIX = "dzp-keyring-capability-probe-"


def _keyring_delete_best_effort(account: str) -> None:
    """Best-effort cleanup of this module's own probe entries. Mirrors
    `crypto._keyring_get`'s own fail-soft convention (swallow, never raise)
    -- a cleanup failure must never surface as, or be conflated with, this
    module's capability-detection result. Uses `_crypto.KEYRING_SERVICE`
    (the SAME service namespace `_keyring_get`/`_keyring_set` already use),
    never a second service name."""
    try:
        _crypto.refuse_real_keyring_without_test_guards()  # SEC-KEYRINGGUARDCWD-9.13.0-P2-001 (swallowed below: nothing is sent)
        import keyring

        keyring.delete_password(_crypto.KEYRING_SERVICE, account)
    except Exception:
        pass


def _classify_generic_keyring_exception(exc: Exception, *, context: str) -> KeyringCapability:
    """Maps an exception raised by `probe_keyring_functional`'s injected (or
    default, real) get/set callables to one of the six typed states. Only
    `ImportError` and the REAL `keyring.errors` classes (when importable)
    are recognized as non-`misconfigured` outcomes -- same
    fail-loud-into-least-trusted-bucket discipline as
    `_classify_secretstorage_exception`."""
    if isinstance(exc, ImportError):
        return KeyringCapability(
            "unavailable", None, f"keyring package not installed ({context})"
        )
    try:
        import keyring.errors as _kerr
    except ImportError:
        return KeyringCapability(
            "unavailable", None, f"keyring package not installed ({context})"
        )

    no_keyring_cls = getattr(_kerr, "NoKeyringError", ())
    locked_cls = getattr(_kerr, "KeyringLocked", ())
    if isinstance(exc, no_keyring_cls):
        return KeyringCapability(
            "unavailable", "keyring", f"no keyring backend is configured ({context})"
        )
    if isinstance(exc, locked_cls):
        return KeyringCapability(
            "locked", "keyring", f"the keyring backend is locked ({context})"
        )

    exc_name = type(exc).__name__
    if "AccessDenied" in exc_name or "PermissionDenied" in exc_name or "Denied" in exc_name:
        return KeyringCapability("denied", "keyring", f"keyring access denied ({context})")

    return KeyringCapability(
        "misconfigured", "keyring", f"unexpected keyring failure: {exc_name} ({context})"
    )


def probe_keyring_functional(
    *,
    get: "Callable[[str], str | None] | None" = None,
    set_: "Callable[[str, str], None] | None" = None,
    delete: "Callable[[str], None] | None" = None,
) -> KeyringCapability:
    """Generic cross-platform functional probe: attempts a real
    write-then-read round trip against a FRESH, RANDOMLY-GENERATED probe
    account (never a caller-supplied or fixed account name -- see
    `_PROBE_ACCOUNT_PREFIX`), using the SAME `cortex.crypto._keyring_get`/
    `_keyring_set` boundary `owner_identity.py`'s pepper machinery already
    calls (never a second, parallel keyring entrypoint -- see
    `test_default_get_set_are_the_real_crypto_boundary_functions`).

    `get`/`set_`/`delete` are injectable for tests (ABSOLUTE TRAP GUARD, see
    module docstring); production callers omit them and get
    `cortex.crypto._keyring_get`/`_keyring_set`/this module's own
    `_keyring_delete_best_effort`.

    This function's ENTIRE purpose is capability detection, not accessing a
    real credential -- it must never be able to read or overwrite an
    existing owner-identity pepper or Cortex encryption-key entry. Using a
    fresh random account per call (mirroring `owner_identity.py`'s own
    per-enrollment pepper_ref discipline) makes that collision structurally
    impossible, the same principle already applied there.
    """
    getter = get or _crypto._keyring_get
    setter = set_ or _crypto._keyring_set
    deleter = delete or _keyring_delete_best_effort

    account = _PROBE_ACCOUNT_PREFIX + os.urandom(8).hex()
    probe_value = os.urandom(8).hex()

    try:
        setter(account, probe_value)
    except Exception as exc:
        return _classify_generic_keyring_exception(exc, context="probe-write")

    try:
        readback = getter(account)
    except Exception as exc:
        return _classify_generic_keyring_exception(exc, context="probe-read")
    finally:
        # A cleanup failure -- including from an INJECTED test double, not
        # just the real default -- must never mask or replace the
        # capability result computed above/below. Swallowed unconditionally
        # here, mirroring `_keyring_delete_best_effort`'s own fail-soft
        # discipline for the production default.
        try:
            deleter(account)
        except Exception:
            pass

    if readback is None:
        return KeyringCapability(
            "entry_missing", "keyring", "probe write succeeded but readback returned no entry"
        )
    if readback != probe_value:
        return KeyringCapability(
            "misconfigured", "keyring", "probe readback did not match the written probe value"
        )
    return KeyringCapability("available", "keyring", "keyring probe write/read round-trip succeeded")


# ---------------------------------------------------------------------------
# Headless terminal-configured key source (§18.3)
# ---------------------------------------------------------------------------

HEADLESS_KEY_SOURCE_ENV_VAR = "DZP_CORTEX_OWNER_KEYRING_KEY_SOURCE"


def headless_key_source_capability(
    *,
    env: "Mapping[str, str] | None" = None,
    env_var: str = HEADLESS_KEY_SOURCE_ENV_VAR,
) -> KeyringCapability:
    """§18.3's headless fallback: "Supported headless Linux uses an explicit
    terminal-configured key source backed by an owner-protected file
    reference or process environment ... Secrets never enter brain.db, the
    preference mirror, diagnostics, shell history guidance, URLs, or logs."

    CLASSIFICATION-ONLY: reports whether a usable source is CONFIGURED, and
    if malformed, WHY (never the value itself in `detail`) -- it does not
    return the actual secret bytes. See `resolve_headless_key_source` for
    the in-memory-only value resolution this function's `available` state
    is a precondition for.

    State mapping (deliberately distinct from the OS-keyring states'
    meaning, but reusing the SAME six-state vocabulary per governing §18.3):
    - `unavailable`  -- `env_var` is unset/empty: no key-source mechanism is
                        configured at all (parallels "no keyring backend").
    - `entry_missing`-- `env_var` is a `file:` reference whose target file
                        does not exist: the reference exists but its content
                        does not (parallels "account has no stored value").
    - `denied`        -- the referenced file exists but could not be read
                        due to a permissions error.
    - `misconfigured`-- the value (raw or file-resolved) fails to decode as
                        a 32-byte key, or an unexpected OS error occurred
                        reading the file.
    - `available`     -- the value resolves cleanly to a 32-byte key.
    `env` defaults to the real `os.environ` (not a hidden fixed mapping) so
    production callers need no extra plumbing; tests always pass an explicit
    mapping.
    """
    mapping = env if env is not None else os.environ
    raw = mapping.get(env_var)
    if not raw:
        return KeyringCapability(
            "unavailable", "headless-env", f"{env_var} is not set"
        )
    try:
        _crypto._decode_key_value(raw)
    except CortexKeyUnavailableError as exc:
        # `_decode_key_value`'s own exception messages are static/shape
        # descriptions ("resolved key is N bytes, expected 32", "env/key
        # value is not valid base64") -- never the raw value itself; still
        # classified generically here rather than echoed, matching this
        # module's own redaction discipline.
        return KeyringCapability(
            "misconfigured", "headless-env", f"configured key source is invalid: {type(exc).__name__}"
        )
    except FileNotFoundError:
        return KeyringCapability(
            "entry_missing", "headless-env", f"{env_var} references a file that does not exist"
        )
    except PermissionError:
        return KeyringCapability(
            "denied", "headless-env", f"{env_var} references a file that could not be read (denied)"
        )
    except OSError as exc:
        return KeyringCapability(
            "misconfigured", "headless-env", f"configured file: key source could not be read: {type(exc).__name__}"
        )
    return KeyringCapability("available", "headless-env", f"{env_var} resolves to a usable key")


def resolve_headless_key_source(
    *,
    env: "Mapping[str, str] | None" = None,
    env_var: str = HEADLESS_KEY_SOURCE_ENV_VAR,
) -> bytes:
    """Resolve the headless-configured key source to raw bytes. NEVER
    logs/prints the value -- callers inherit that discipline and must not
    either (see module docstring's SECRETS NEVER REACH LOGS section).
    Reuses `crypto._decode_key_value` (the SAME `file:<path>` / raw-base64
    parsing `crypto.resolve_key` already uses for the UNRELATED Cortex
    data-encryption-key env var) rather than a second parsing
    implementation -- one parser, two independent env vars.

    Raises `CortexKeyUnavailableError` if `env_var` is unset/empty, or if
    the configured value is present but malformed -- the SAME error type
    `crypto.resolve_key`/`_decode_key_value` already raise for their own
    structurally identical failure, so callers have one exception type to
    catch for "a configured key-source value could not be decoded,"
    regardless of which of the two secret classes it came from.
    """
    mapping = env if env is not None else os.environ
    raw = mapping.get(env_var)
    if not raw:
        raise CortexKeyUnavailableError(
            f"{env_var} is not set; no headless key source is configured"
        )
    return _crypto._decode_key_value(raw)


# ---------------------------------------------------------------------------
# Top-level orchestrator
# ---------------------------------------------------------------------------


def detect_capability(
    *,
    linux_desktop: bool = False,
    headless: bool = False,
    connector: "Callable[[], object] | None" = None,
    env: "Mapping[str, str] | None" = None,
    get: "Callable[[str], str | None] | None" = None,
    set_: "Callable[[str, str], None] | None" = None,
) -> KeyringCapability:
    """Single entrypoint a future onboarding/enrollment screen (UI-27) calls
    BEFORE enrollment to decide what to show the owner. Routes to the
    correct probe per §18.3's own platform split:

    - `headless=True` -> `headless_key_source_capability` (terminal-
      configured key source). Checked FIRST and unconditionally short-
      circuits: a headless target NEVER attempts a D-Bus/keyring probe, even
      if a `connector`/`get`/`set_` happens to be supplied -- §18.3's
      no-silent-downgrade principle ("the localhost browser UI is reported
      as unavailable when there is no local graphical browser... does not
      weaken loopback binding or introduce remote access to make a headless
      browser session appear supported") extended here: this function must
      never silently fall through from a headless-appropriate check to a
      desktop-appropriate one just because a desktop-shaped callable was
      passed in.
    - `linux_desktop=True` (and not headless) -> `linux_desktop_dbus_preflight`
      (Secret Service D-Bus preflight).
    - Otherwise (Windows, macOS, non-preflighted platforms) ->
      `probe_keyring_functional` (the generic cross-platform functional
      probe).

    `linux_desktop` and `headless` are CALLER-SUPPLIED (this module does not
    itself detect the OS/desktop-session class -- that is `cortex/paths.py`'s
    and the increment-1 platform-directory service's job, not this
    capability model's) and are mutually exclusive by construction: passing
    both `True` is a caller programming error and raises `ValueError`
    rather than silently picking one.
    """
    if linux_desktop and headless:
        raise ValueError("linux_desktop and headless are mutually exclusive")
    if headless:
        return headless_key_source_capability(env=env)
    if linux_desktop:
        return linux_desktop_dbus_preflight(connector=connector)
    return probe_keyring_functional(get=get, set_=set_)
