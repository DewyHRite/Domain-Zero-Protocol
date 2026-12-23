"""Owner identity: Argon2id password verifier CRUD + enrollment state machine
(v9.13.0 UI-06, Phase 2 -- governing spec
`docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
§6.2, 2026-08-09 engineering plan UI-06 row).

Argon2id work-factor parameters are REUSED VERBATIM from
`cortex/crypto.py::ARGON2_PARAMS` (the SAME tuning already used for Cortex
`brain.db` encryption-key derivation) -- not reinvented or re-tuned here, per
the task brief's explicit "reuse, do not reinvent" instruction.

Storage model (governing §6.2; table owned by UI-05's
`cortex/control/store.py`, `control.db::owner_identity`, singleton row
`CHECK (id = 1)`):

    verifier_hash        base64 Argon2id digest of (password [+ pepper])
    verifier_salt        base64 16-byte random salt, freshly regenerated on
                          every enroll/reenroll/change_password
    verifier_algorithm   "argon2id" -- this module's only supported algorithm
    verifier_version     THIS MODULE's own verifier-RECORD-SHAPE version
                          (`VERIFIER_RECORD_VERSION`, independent of
                          argon2-cffi's internal version field and of
                          crypto.py's SQLCipher/escrow versioning) -- bump
                          only if the stored row's SHAPE changes, never on a
                          routine re-hash/rotation
    verifier_params       JSON: {memory_cost, time_cost, parallelism,
                          hash_len, "pepper": bool} -- the bool records
                          whether THIS row's hash was computed with a pepper
                          mixed in, so verify() never has to guess
    keyring_pepper_ref    NULL if no pepper was used (documented degraded
                          fallback -- see `_warn_pepper_fallback`); otherwise
                          an OPAQUE, randomly generated per-enrollment token
                          (`os.urandom(16).hex()`) used as the OS-keyring
                          ACCOUNT name for `cortex.crypto._keyring_get`/
                          `_keyring_set` (the SAME `KEYRING_SERVICE =
                          "dzp-cortex"` those functions already hardcode --
                          no new keyring service is introduced here). A
                          random per-row token, rather than a fixed literal
                          like "default" or a deterministic
                          install-id-derived label, makes an account-name
                          collision with crypto.py's own encryption-key
                          account ("default") -- or with any other
                          owner-identity row, on this or any other install
                          sharing the same OS keyring -- structurally
                          impossible. This is the same principle later
                          formalized for SIEM export-connector credentials
                          ("never a bare literal such as 'default'"; account
                          namespaced so no two credential classes can ever
                          resolve to the same (service, account) tuple),
                          applied here proactively since this module predates
                          that condition's own task and the live
                          2026-08-10 keyring-collision incident it responds
                          to.

Never stores plaintext or reversible password material (governing §6.2): the
password itself is never written anywhere; `verifier_hash` is a one-way
Argon2id digest, and the pepper (when used) lives ONLY in the OS keyring,
never in `control.db` -- only an opaque reference to it does.

Fail-closed discipline: a malformed/corrupt verifier row raises
`OwnerVerifierCorruptError` (never a bare parsing exception whose message or
chained traceback could echo fragments of the raw stored bytes -- caught
narrowly and re-raised `from None` with a static, material-free message). A
keyring that becomes unavailable AFTER a pepper-bearing enrollment raises
`OwnerKeyringPepperUnavailableError` rather than either (a) silently
verifying without the pepper, which would just always fail with a
misleading "wrong password" signal, or (b) silently treating the account as
pepper-less, which is exactly the "silently weaker" state governing §6.2's
fallback language forbids.

Nothing in this module calls `logging` or `print` with secret material. The
one fail-soft `print` (keyring unavailable AT ENROLL/REENROLL/CHANGE time)
is a static, reviewed string with zero interpolated secret content -- see
`_warn_pepper_fallback`.

RISK REGISTER ITEM 3 (inherited from `store.py`'s module docstring, and
directly applicable here): this module never imports `store.py`'s
`brain.db` engine, opens a `brain.db` connection, or depends on the
vector/embedding stack. Every function here operates purely on the
`sqlite3.Connection` its caller already opened against `control.db` (e.g.
via `cortex.control.store.connect()`).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from typing import Callable

from .. import crypto as _crypto
from .. import paths as _paths
from ..errors import (
    OwnerAlreadyEnrolledError,
    OwnerPreviouslyEnrolledError,
    OwnerKeyringPepperUnavailableError,
    OwnerNotEnrolledError,
    OwnerReenrollNotAuthorizedError,
    OwnerVerificationFailedError,
    OwnerVerifierCorruptError,
)

VERIFIER_ALGORITHM = "argon2id"
# This module's OWN verifier-record shape version -- bump only if the STORED
# ROW's SHAPE changes (e.g. a new required verifier_params key), never on a
# routine re-hash/rotation. Independent of control.db's schema_meta (that
# governs the TABLE shape; this governs the ROW CONTENT contract within the
# existing table shape).
VERIFIER_RECORD_VERSION = 1

_REQUIRED_PARAM_KEYS = ("memory_cost", "time_cost", "parallelism", "hash_len")
_PEPPER_SEPARATOR = b"\x1f"  # ASCII unit separator; documented, not itself security-critical


def _utc_now_iso() -> str:
    """RFC 3339 UTC instant, matching the project's time-authority convention
    (governing spec §7.5; the SAME format `profile_revisions.occurred_at`
    fixtures already use in `tests/brain/test_cortex_control_store.py`)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _warn_pepper_fallback() -> None:
    """Fail-soft stderr notice, fired ONLY when enrollment/reenrollment/
    password-change proceeds WITHOUT a keyring pepper because the OS keyring
    was unavailable. Static string, zero interpolated content -- see the
    module docstring's redaction discipline. Mirrors the fail-soft warning
    convention already established by `crypto.py::_harden_windows_acl`."""
    print(
        "WARNING: OS keyring unavailable; owner verifier stored WITHOUT a "
        "keyring pepper (documented degraded fallback, governing spec §6.2). "
        "Re-enroll once the keyring is available to upgrade this record.",
        file=sys.stderr,
    )


def _argon2_hash(password: str, salt: bytes, pepper: "bytes | None", params: dict) -> bytes:
    from argon2.low_level import Type, hash_secret_raw

    secret = password.encode("utf-8")
    if pepper:
        secret = secret + _PEPPER_SEPARATOR + pepper
    return hash_secret_raw(
        secret=secret,
        salt=salt,
        time_cost=params["time_cost"],
        memory_cost=params["memory_cost"],
        parallelism=params["parallelism"],
        hash_len=params["hash_len"],
        type=Type.ID,
    )


#: SIEM taxonomy values for the one telemetry event this module emits
#: (v9.13.0 train row A6.2, `SEC-CORTEXUI-9.13.0-066`). Both are entries in
#: `audit.py`'s CLOSED `TYPE_CATALOGUE`/`SOURCE_COMPONENTS` frozensets --
#: named here as module constants so this module and its tests reference one
#: definition, never two string literals that could silently drift apart.
PEPPER_FALLBACK_EVENT_TYPE = "crypto.keyring_pepper_fallback"
PEPPER_FALLBACK_SOURCE_COMPONENT = "owner_identity"


def _emit_pepper_fallback_event(conn: sqlite3.Connection, install_id: str) -> None:
    """Durable, auditable counterpart to `_warn_pepper_fallback()`'s stderr
    line (v9.13.0 train row A6.2, `SEC-CORTEXUI-9.13.0-066`).

    WHY IT EXISTS: the stderr warning goes to the launcher's terminal, which
    the browser owner is not reading, so a permanently weaker verifier could
    be created with no record anyone could later act on. This writes ONE
    metadata-only `siem_events` row through the SAME single writer choke
    point every other event in this project uses (`audit.record_event()`) --
    never a second, private writer into `siem_events`.

    Metadata only, by construction: `record_event()`'s keyword-only signature
    makes it structurally impossible to pass free-text or secret-shaped
    material (see its own docstring). No pepper, no pepper reference, no
    password, no exception text is passed or logged here.

    `error_detail_code` is deliberately left `None`: the closed
    `ERROR_DETAIL_CODES` taxonomy has no truthful member for "the OS keyring
    was unavailable", and row A6.2 mandates ZERO error-code growth. A wrong
    code would be worse than an absent one.

    NEVER RAISES. A telemetry sink that cannot write must never turn a
    successful (if degraded) enrollment into a failure -- the owner would be
    locked out of their own install by an audit problem. A failure to emit is
    swallowed but made VISIBLE on stderr, matching the "visible, never
    silent" best-effort posture `cortex_ui/launcher.py`'s macOS-migration
    audit emitter already establishes for the same class of hook.
    """
    try:
        from . import audit as _audit

        _audit.record_event(
            conn,
            event_class="crypto",
            type=PEPPER_FALLBACK_EVENT_TYPE,
            severity="warning",
            source_component=PEPPER_FALLBACK_SOURCE_COMPONENT,
            install_id=install_id,
            outcome="fail",
        )
    except Exception as exc:  # best-effort audit hook -- never fatal
        print(
            "WARNING: the owner-verifier keyring-pepper fallback could not be "
            f"recorded to the telemetry ledger ({type(exc).__name__}); the "
            "enrollment itself was NOT affected, but this degradation now "
            "exists ONLY as the stderr warning above.",
            file=sys.stderr,
        )


def _generate_pepper(
    *,
    use_keyring_pepper: bool,
    conn: "sqlite3.Connection | None" = None,
    audit_install_id: "str | None" = None,
) -> "tuple[bytes | None, str | None, bool]":
    """Attempt to mint and store a fresh random pepper under a brand-new,
    per-call opaque keyring account. Returns
    ``(pepper_bytes_or_None, keyring_pepper_ref_or_None, keyring_pepper_used)``.

    NEVER raises: keyring unavailability is the documented fallback path,
    not an error, so callers always get a usable (possibly pepper-less)
    result. Any exception from `crypto._keyring_set` (missing `keyring`
    package, OS credential-store denial, etc.) is caught here and converted
    into the fallback outcome plus a surfaced (non-secret) warning.

    `conn`/`audit_install_id` (v9.13.0 train row A6.2,
    `SEC-CORTEXUI-9.13.0-066`) are OPTIONAL telemetry plumbing, threaded down
    from the caller that has them (`control.db` carries no `install_id` of
    its own -- it cannot be recovered here). When BOTH are supplied, the
    fallback branch ALSO emits one `siem_events` row via
    `_emit_pepper_fallback_event()`. When either is absent the behaviour is
    byte-for-byte the pre-A6.2 behaviour -- stderr only -- so every existing
    caller and test is unaffected and no emission is ever fabricated from a
    partial context.

    NOTE the branch placement: the event fires ONLY in the `except` arm, i.e.
    only when the keyring genuinely failed. A caller that deliberately passes
    `use_keyring_pepper=False` returns from the guard clause above and emits
    nothing -- an intentional opt-out is not a degradation, and reporting it
    as one would be a false security event.
    """
    if not use_keyring_pepper:
        return None, None, False
    pepper = os.urandom(32)
    pepper_ref = f"owner-pepper-{os.urandom(16).hex()}"
    try:
        _crypto._keyring_set(pepper_ref, base64.b64encode(pepper).decode())
    except Exception:
        _warn_pepper_fallback()
        if conn is not None and audit_install_id:
            _emit_pepper_fallback_event(conn, audit_install_id)
        return None, None, False
    return pepper, pepper_ref, True


def _fetch_pepper(pepper_ref: str) -> "bytes | None":
    """Best-effort pepper fetch. `crypto._keyring_get` already swallows any
    keyring-backend failure and returns None (see its own docstring) -- this
    wrapper additionally treats a corrupt/non-base64 stored value as
    "unavailable" rather than crashing, since surviving a torn keyring write
    is exactly the class of failure this fallback path exists for."""
    _crypto.reset_keyring_get_status()
    raw = _crypto._keyring_get(pepper_ref)
    if raw is None:
        return None
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None


def get_enrollment_state(conn: sqlite3.Connection) -> str:
    """``"not_enrolled"`` | ``"enrolled"`` -- never raises; absence of a row
    IS ``"not_enrolled"``, not an error condition."""
    row = conn.execute(
        "SELECT enrollment_state FROM owner_identity WHERE id = 1"
    ).fetchone()
    if row is None:
        return "not_enrolled"
    return row[0] or "not_enrolled"


def is_enrolled(conn: sqlite3.Connection) -> bool:
    return get_enrollment_state(conn) == "enrolled"


def revival_proof(conn: sqlite3.Connection, scope: str) -> "str | None":
    """A value only this install's enrolled owner record produces, or None with
    no owner. A tab that was signed in keeps it, to show after a restart that
    the server on its port is still the same install. Keyed by the verifier's
    random salt, never by the password hash, so it says nothing about the
    password. It changes with every password change. `scope` names the
    repository, because projects that share a store share this record."""
    row = conn.execute(
        "SELECT verifier_salt FROM owner_identity WHERE id = 1 AND enrollment_state = 'enrolled'"
    ).fetchone()
    if row is None or not row[0]:
        return None
    salt = row[0] if isinstance(row[0], bytes) else str(row[0]).encode("utf-8")
    return hmac.new(salt, b"cortex-ui-revival-v2:" + scope.encode("utf-8"), hashlib.sha256).hexdigest()


def status(conn: sqlite3.Connection) -> dict:
    """Non-secret enrollment summary. NEVER includes `verifier_hash`,
    `verifier_salt`, or pepper material -- safe to surface directly to a
    future UI/API layer (UI-18 auth, UI-21 keyring-capability model)."""
    row = conn.execute(
        "SELECT enrollment_state, verifier_algorithm, verifier_version, "
        "keyring_pepper_ref, created_at, updated_at "
        "FROM owner_identity WHERE id = 1"
    ).fetchone()
    if row is None:
        return {
            "enrollment_state": "not_enrolled",
            "verifier_algorithm": None,
            "verifier_version": None,
            "keyring_pepper_used": False,
            "created_at": None,
            "updated_at": None,
        }
    return {
        "enrollment_state": row[0],
        "verifier_algorithm": row[1],
        "verifier_version": row[2],
        "keyring_pepper_used": row[3] is not None,
        "created_at": row[4],
        "updated_at": row[5],
    }


def _write_verifier_row(
    conn: sqlite3.Connection,
    password: str,
    *,
    use_keyring_pepper: bool,
    created_at: "str | None",
    audit_install_id: "str | None" = None,
    before_write: "Callable[[], None]" = lambda: None,
) -> dict:
    if not password:
        raise ValueError("password must be a non-empty string")

    salt = os.urandom(16)
    params = dict(_crypto.ARGON2_PARAMS)
    # A6.2: `conn` is the caller's already-open `control.db` connection --
    # the SAME database `siem_events` lives in, so the telemetry row needs no
    # second connection. It is written and committed by `record_event()`'s own
    # transaction BEFORE the verifier INSERT below, which is the correct
    # ordering for an honesty mechanism: if the verifier write later fails,
    # the record that "the keyring was unavailable during this attempt" is
    # still true and still durable.
    pepper, pepper_ref, keyring_pepper_used = _generate_pepper(
        use_keyring_pepper=use_keyring_pepper,
        conn=conn,
        audit_install_id=audit_install_id,
    )
    try:
        verifier_hash = _argon2_hash(password, salt, pepper, params)
        now = _utc_now_iso()
        stored_params = {**params, "pepper": keyring_pepper_used}

        before_write()
        conn.execute(
            "INSERT INTO owner_identity "
            "(id, enrollment_state, verifier_hash, verifier_salt, verifier_algorithm, "
            " verifier_version, verifier_params, keyring_pepper_ref, created_at, updated_at) "
            "VALUES (1, 'enrolled', ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            " enrollment_state = excluded.enrollment_state, "
            " verifier_hash = excluded.verifier_hash, "
            " verifier_salt = excluded.verifier_salt, "
            " verifier_algorithm = excluded.verifier_algorithm, "
            " verifier_version = excluded.verifier_version, "
            " verifier_params = excluded.verifier_params, "
            " keyring_pepper_ref = excluded.keyring_pepper_ref, "
            " updated_at = excluded.updated_at",
            (
                base64.b64encode(verifier_hash).decode(),
                base64.b64encode(salt).decode(),
                VERIFIER_ALGORITHM,
                VERIFIER_RECORD_VERSION,
                json.dumps(stored_params, sort_keys=True),
                pepper_ref,
                created_at or now,
                now,
            ),
        )
    except BaseException:
        # Not stored, so nothing refers to the pepper made above. A failed commit is left alone: it may have landed.
        if pepper_ref is not None:
            _crypto.keyring_forget(pepper_ref)
        raise
    conn.commit()
    return {"enrollment_state": "enrolled", "keyring_pepper_used": keyring_pepper_used}


#: The one terminal command that legitimately recovers a vanished owner. Named
#: here as a literal (not imported from `cortex_ui.launcher`, which this package
#: must never depend on); `tests/cortex_ui/test_owner_enroll_after_delete.py`
#: pins that it never drifts from the launcher's `OWNER_PASSWORD_RESET_COMMAND`.
_RECOVERY_COMMAND = "python dzp.py cortex-ui --reset-owner-password"


def _ledger_ctx(conn: sqlite3.Connection) -> "tuple | None":
    """`(repo_root, config)` when `conn` came from `store.connect()`, else
    `None`. Shape-checked (not merely truthy) so a test double that answers any
    attribute lookup can never be mistaken for install identity."""
    ctx = getattr(conn, "ledger_ctx", None)
    if isinstance(ctx, tuple) and len(ctx) == 2:
        return ctx
    return None


def previously_enrolled_verdict(conn: sqlite3.Connection) -> str:
    """AMD10-105 (`ISS-ENROLLAFTERDELETE-9.13.0-001`): what the install ledgers
    say about whether an owner was EVER enrolled for the install `conn` was
    opened for -- `"recorded"` | `"unreadable"` | `"unresolvable"` | `"none"` |
    `"untracked"`. See
    `cortex.paths.owner_enrollment_ledger_verdict()` for the exact meaning of
    each value.

    `"untracked"` for any connection that did not come from
    `cortex.control.store.connect()` (no `ledger_ctx`): an in-memory unit-test
    database or a raw `sqlite3.connect` has no install identity to look up, so
    no ledger opinion is applied and behaviour is exactly the pre-AMD10-105
    behaviour."""
    ctx = _ledger_ctx(conn)
    if ctx is None:
        return "untracked"
    return _paths.owner_enrollment_ledger_verdict(*ctx)


def _record_owner_enrolled(conn: sqlite3.Connection) -> None:
    """Stamp the sticky `owner_enrolled` flag into both install ledgers. A
    no-op for a connection without install identity. Never raises (the
    underlying `paths.record_owner_enrolled()` is loud-but-non-fatal)."""
    ctx = _ledger_ctx(conn)
    if ctx is None:
        return
    _paths.record_owner_enrolled(*ctx)


def _backfill_owner_enrolled_after_verify(conn: sqlite3.Connection) -> None:
    """An install enrolled BEFORE AMD10-105 shipped has ledger records with no
    `owner_enrolled` flag. The first successful sign-in proves an owner exists
    NOW, so it stamps the flag -- PER LEDGER (`SEC-ENROLLLEDGER-9.13.0-P3-002`):
    a flag lost from one ledger while the other kept it is restored, rather than
    "either has it" being read as "both are fine". Idempotent and cheap when
    nothing needs healing (two file reads, no lock, no write). Deliberately
    cannot fail a login -- a bookkeeping problem here must never turn a correct
    password into a rejection."""
    try:
        _record_owner_enrolled(conn)
    except Exception as exc:  # never let bookkeeping affect the verify result
        print(
            "WARNING (ISS-ENROLLAFTERDELETE-9.13.0-001): could not backfill the "
            f"owner-enrollment record in the install ledger ({type(exc).__name__}); "
            "sign-in itself was NOT affected.",
            file=sys.stderr,
        )


def backfill_owner_enrolled_at_startup(conn: sqlite3.Connection) -> None:
    """USER ruling (c), 2026-09-29 (`SEC-ENROLLLEDGER-9.13.0-P3-002`): stamp the
    ledger flag when the SERVICE STARTS for an install that already has an owner,
    not only after the next successful sign-in -- this closes the window on an
    upgraded install between "AMD10-105 shipped" and "the owner next signs in",
    during which a `control.db` deletion would still look like a first run.

    Only ever STAMPS an install that is enrolled right now: a fresh install (no
    owner) and a vanished owner (no owner row) are never stamped here, so this can
    neither pre-empt a legitimate first enrollment nor launder a deletion. A
    connection without install identity (`ledger_ctx` absent) is a no-op. NEVER
    raises: a bookkeeping problem must not stop the service from starting."""
    try:
        if _ledger_ctx(conn) is None or not is_enrolled(conn):
            return
        _record_owner_enrolled(conn)
    except Exception as exc:
        print(
            "WARNING (ISS-ENROLLAFTERDELETE-9.13.0-001): could not backfill the "
            f"owner-enrollment record at service start ({type(exc).__name__}); the "
            "service start was NOT affected.",
            file=sys.stderr,
        )


#: `crypto.owner_enroll_refused` (USER ruling (b), 2026-09-29,
#: `SEC-ENROLLLEDGER-9.13.0-P2-002`): one durable SIEM row when a first-run
#: enrollment is refused because the install ledger proves (or cannot rule out)
#: a previous owner. A DECLARED SIBLING of `crypto.owner_password_reset` and
#: `crypto.keyring_pepper_fallback`, for the same reason those are siblings: a
#: refused takeover attempt is a different fact from a routine key operation.
ENROLL_REFUSED_EVENT_TYPE = "crypto.owner_enroll_refused"

#: At most one refusal row per install per this many seconds. The route is
#: reachable by anyone who can reach the first-run form, so without a bound an
#: unauthenticated poller could grow `control.db` and the hash chain without
#: limit. The refusal itself is NOT rate-limited (it always refuses); only the
#: telemetry row is.
ENROLL_REFUSED_DEDUPE_SECONDS = 300


def _emit_enroll_refused_event(conn: sqlite3.Connection, verdict: str) -> None:
    """Best-effort, deduplicated SIEM row for a refused enrollment, through the
    SAME single writer choke point as every other event
    (`audit.record_event()`). Metadata only by construction (see that function's
    keyword-only signature): no password, no path, no exception text. NEVER
    raises -- a telemetry problem must not change the refusal, and is reported
    on stderr instead of swallowed. A no-op for a connection without install
    identity (`ledger_ctx` absent)."""
    try:
        ctx = _ledger_ctx(conn)
        if ctx is None:
            return
        install_id = _paths.install_id(ctx[0])
        cutoff = (
            datetime.now(timezone.utc) - timedelta(seconds=ENROLL_REFUSED_DEDUPE_SECONDS)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent = conn.execute(
            "SELECT 1 FROM siem_events WHERE type = ? AND install_id = ? "
            "AND occurred_at >= ? LIMIT 1",
            (ENROLL_REFUSED_EVENT_TYPE, install_id, cutoff),
        ).fetchone()
        if recent is not None:
            return
        from . import audit as _audit

        _audit.record_event(
            conn,
            event_class="crypto",
            type=ENROLL_REFUSED_EVENT_TYPE,
            severity="error",
            source_component="owner_identity",
            install_id=install_id,
            outcome="denied",
            error_detail_code="operation_conflict",
            override_reason=(
                "install ledger records a prior owner enrollment"
                if verdict == "recorded"
                else (
                    "install ledger location cannot be resolved"
                    if verdict == "unresolvable"
                    else "install ledger cannot be read"
                )
            ),
        )
    except Exception as exc:  # best-effort audit hook -- never fatal
        print(
            "WARNING: the refused owner enrollment could not be recorded to the "
            f"telemetry ledger ({type(exc).__name__}); the enrollment was still "
            "refused, but this attempt now exists only in the service's own output.",
            file=sys.stderr,
        )


def enroll_refusal_summary(conn: sqlite3.Connection) -> "tuple[int, str | None]":
    """`(count, most_recent_occurred_at)` of `crypto.owner_enroll_refused` rows
    in this `control.db` -- what the terminal recovery ceremony shows the owner,
    because after a deletion the owner cannot sign in to a dashboard to look
    (`SEC-ENROLLLEDGER-9.13.0-P2-002`). The count is of ROWS, and rows are
    deduplicated to one per window, so it is a floor on the number of attempts,
    never an exact tally. `(0, None)` when there are none OR the table cannot be
    read; never raises."""
    try:
        row = conn.execute(
            "SELECT COUNT(*), MAX(occurred_at) FROM siem_events WHERE type = ?",
            (ENROLL_REFUSED_EVENT_TYPE,),
        ).fetchone()
        return int(row[0]), (row[1] if row[0] else None)
    except Exception:
        return 0, None


def _warn_enroll_refused(verdict: str) -> None:
    """Static, secret-free stderr notice for a refused first-run enrollment.
    The service's enroll route deliberately collapses every enroll failure into
    a stable `operation_conflict` (governing Sec11.1), so the browser cannot say
    WHY. This stderr line reaches a terminal only when the service runs in the
    FOREGROUND; an auto-launched (session-start) service writes it to the
    launcher log (`.protocol-state/logs/cortex-ui-launcher.log`), which nobody is
    watching -- which is why the refusal is ALSO recorded as a durable SIEM event
    (`_emit_enroll_refused_event`) and reported by the terminal recovery
    ceremony (`SEC-ENROLLLEDGER-9.13.0-P2-002`). Never interpolates the
    password, a path or exception text."""
    if verdict == "recorded":
        text = (
            "[cortex] REFUSED first-run owner enrollment "
            "(ISS-ENROLLAFTERDELETE-9.13.0-001): this install's ledger records that an "
            "owner was previously enrolled, but control.db holds no owner record (was "
            "control.db deleted or reset?). Enrollment is refused so that nobody can "
            "take over this UI by deleting control.db. If you are the owner, run "
            f"'{_RECOVERY_COMMAND}' in a terminal to set a new owner password."
        )
    elif verdict == "unresolvable":
        # `SEC-ENROLLLEDGER-9.13.0-P3-030`: no ledger FILE is involved -- the per-user location
        # cannot be resolved -- so "repair or remove" would point at a file that does not exist.
        text = (
            "[cortex] REFUSED first-run owner enrollment "
            "(ISS-ENROLLAFTERDELETE-9.13.0-001): the per-user Cortex install-ledger location "
            "cannot be resolved (no ledger file is involved), so it cannot be proven that no "
            "owner was ever enrolled. Make that location resolvable -- on Windows set "
            "LOCALAPPDATA, elsewhere set XDG_DATA_HOME or make the home directory "
            "resolvable -- then start the UI again. (The password reset ceremony will not "
            "proceed either while the location is unresolvable.) (SEC-ENROLLLEDGER-9.13.0-P3-030)"
        )
    else:
        text = (
            "[cortex] REFUSED first-run owner enrollment "
            "(ISS-ENROLLAFTERDELETE-9.13.0-001): the install ledger (installs.json) "
            "cannot be read, so it cannot be proven that no owner was ever enrolled. "
            "Repair or remove that file, then start the UI again. (The password reset "
            "ceremony will not proceed either while the ledger is unreadable.)"
        )
    print(text, file=sys.stderr)


def enroll(
    conn: sqlite3.Connection,
    password: str,
    *,
    use_keyring_pepper: bool = True,
    audit_install_id: "str | None" = None,
) -> dict:
    """``not_enrolled -> enrolled``. Refuses if an owner is already enrolled
    (`OwnerAlreadyEnrolledError`) -- re-enrollment is `reenroll()`'s job,
    which requires an explicit `authorized=True` from a caller that has
    already run governing §6.3's four-gate flow.

    Returns ``{"enrollment_state": "enrolled", "keyring_pepper_used": bool}``.
    That second key has always been returned; v9.13.0 train row A6.2
    (`SEC-CORTEXUI-9.13.0-066`) is what finally makes a caller USE it --
    `cortex_ui.service.auth.AuthService.enroll_owner()` discarded this whole
    dict before that row, so the owner was never told when their verifier had
    been stored in the degraded, pepper-less state.

    `audit_install_id` (A6.2, optional): when supplied, the keyring-fallback
    branch also emits one `siem_events` row -- see `_generate_pepper()`'s own
    docstring for why the id must come from the caller. Omitting it preserves
    the exact pre-A6.2 behaviour.

    Deliberately NOT propagated to `reenroll()`/`change_password()`: A6.2's
    scope is the first-run enrollment route, those two paths have no caller
    that could supply an `install_id` today, and adding an untested,
    unreachable parameter to a credential API is growth without a user.
    """
    if is_enrolled(conn):
        raise OwnerAlreadyEnrolledError(
            "an owner is already enrolled; use reenroll() with an explicit "
            "authorized=True from a caller that has completed the governing "
            "§6.3 four-gate authorization flow, not enroll() again"
        )
    # AMD10-105 (`ISS-ENROLLAFTERDELETE-9.13.0-001`): "no owner row" is only a
    # genuine first run if the install ledgers agree. A deleted/wiped
    # control.db must NOT let anyone enroll. Checked BEFORE the Argon2id hash
    # and BEFORE any keyring pepper is minted, so a refusal writes nothing.
    verdict = previously_enrolled_verdict(conn)
    if verdict in ("recorded", "unreadable", "unresolvable"):
        _warn_enroll_refused(verdict)
        _emit_enroll_refused_event(conn, verdict)
        raise OwnerPreviouslyEnrolledError(
            "no owner is enrolled in control.db, but the install ledger shows an "
            "owner was previously enrolled (or cannot be proven never to have "
            "been); first-run enrollment is refused -- use the terminal owner "
            "password reset ceremony instead"
        )
    result = _write_verifier_row(
        conn,
        password,
        use_keyring_pepper=use_keyring_pepper,
        created_at=None,
        audit_install_id=audit_install_id,
    )
    _record_owner_enrolled(conn)
    return result


def reenroll(
    conn: sqlite3.Connection,
    password: str,
    *,
    authorized: bool,
    use_keyring_pepper: bool = True,
) -> dict:
    """Replace the verifier record outright, regardless of current
    enrollment state (covers both a genuine re-enrollment and recovery from
    a corrupt verifier row). This is the enrollment state machine's ONLY
    other transition besides the first `enroll()`, and it is gated on an
    explicit `authorized=True` precondition.

    `authorized=True` is a CALLER-ASSERTED precondition, not a security
    control implemented by this function -- UI-06's scope is the CRUD
    primitive, not the four-gate break-glass authorization flow itself
    (fresh password + terminal step-up + typed confirmation + backup ack),
    which is UI-18/UI-19/UI-35/UI-36's service-layer responsibility. This
    mirrors the existing project convention of a lower layer trusting an
    already-computed precondition from its caller (e.g.
    `crypto.key_recover()` trusting the caller's pre-computed
    `validate_schema` flag rather than re-deriving it itself)."""
    if not authorized:
        raise OwnerReenrollNotAuthorizedError(
            "reenroll() requires authorized=True from a caller that has "
            "already completed the governing §6.3 four-gate authorization "
            "flow; presenting a password alone does not authorize "
            "re-enrollment"
        )
    existing = status(conn)
    result = _write_verifier_row(
        conn,
        password,
        use_keyring_pepper=use_keyring_pepper,
        created_at=existing["created_at"],
    )
    _record_owner_enrolled(conn)
    return result


def verify(conn: sqlite3.Connection, password: str) -> bool:
    """True if `password` matches the enrolled verifier, False on a genuine
    mismatch. Raises `OwnerNotEnrolledError` if no owner is enrolled, and
    `OwnerVerifierCorruptError` if the stored row is malformed -- a corrupt
    record fails CLOSED (never silently treated as "verification failed",
    which would misleadingly suggest the password itself was the problem)."""
    row = conn.execute(
        "SELECT enrollment_state, verifier_hash, verifier_salt, verifier_algorithm, "
        "verifier_version, verifier_params, keyring_pepper_ref "
        "FROM owner_identity WHERE id = 1"
    ).fetchone()
    if row is None or row[0] != "enrolled":
        raise OwnerNotEnrolledError(
            "no enrolled owner identity exists; verify() requires a prior enroll()"
        )

    try:
        (_state, hash_b64, salt_b64, algorithm, version, params_json, pepper_ref) = row
        if algorithm != VERIFIER_ALGORITHM:
            raise ValueError("unsupported verifier algorithm")
        if version != VERIFIER_RECORD_VERSION:
            raise ValueError("unsupported verifier record version")
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(hash_b64, validate=True)
        params = json.loads(params_json)
        for key in _REQUIRED_PARAM_KEYS:
            if key not in params:
                raise ValueError("verifier_params missing a required key")
        uses_pepper = bool(params.get("pepper"))
        if uses_pepper and not pepper_ref:
            raise ValueError(
                "verifier_params claims a pepper but no keyring_pepper_ref is stored"
            )
    except (TypeError, ValueError, KeyError, binascii.Error, json.JSONDecodeError):
        # Deliberately `from None`: never chain the original exception (its
        # message/repr could echo a fragment of the malformed stored bytes)
        # into the surfaced error or its traceback -- see module docstring's
        # redaction discipline.
        raise OwnerVerifierCorruptError(
            "owner_identity verifier record is malformed; failing closed"
        ) from None

    pepper = None
    if uses_pepper:
        pepper = _fetch_pepper(pepper_ref)
        if pepper is None:
            error = OwnerKeyringPepperUnavailableError(
                "this verifier was enrolled with a keyring pepper, but the "
                "OS keyring is unavailable or the pepper entry is missing; "
                "refusing to verify without it rather than silently "
                "weakening the check"
            )
            # AMD10-134: WHY it is unavailable, read on the SAME thread right after the lookup (never on the
            # exception message): "absent" / "no_backend" cannot self-heal, "error" may be transient or a locked
            # keyring, and a stored value that is not valid base64 ("ok" yet unusable) is "corrupt".
            status = _crypto.keyring_get_last_status()
            error.keyring_status = "corrupt" if status == "ok" else status
            raise error

    computed = _argon2_hash(
        password, salt, pepper, {k: params[k] for k in _REQUIRED_PARAM_KEYS}
    )
    matched = hmac.compare_digest(computed, expected)
    if matched:
        _backfill_owner_enrolled_after_verify(conn)
    return matched


def change_password(
    conn: sqlite3.Connection,
    current_password: str,
    new_password: str,
    *,
    use_keyring_pepper: bool = True,
    before_write: "Callable[[], None]" = lambda: None,
) -> dict:
    """Ordinary owner-initiated password change: verifies the CURRENT
    password first (raises `OwnerVerificationFailedError` on mismatch, and
    propagates `OwnerNotEnrolledError`/`OwnerVerifierCorruptError`/
    `OwnerKeyringPepperUnavailableError` unchanged from `verify()`), then
    writes a fresh verifier row via the SAME write path `reenroll()` uses --
    ordinary knowledge of the current password IS the authorization for an
    ordinary password change (distinct from `reenroll()`'s break-glass
    `authorized=True` precondition, which covers the NO-current-password
    recovery path). `before_write` runs after the hashing, just before the
    row is written, and may raise to refuse: the stored password then stays
    as it was."""
    if not verify(conn, current_password):
        raise OwnerVerificationFailedError(
            "current password verification failed; refusing password change"
        )
    existing = status(conn)
    return _write_verifier_row(
        conn,
        new_password,
        use_keyring_pepper=use_keyring_pepper,
        created_at=existing["created_at"],
        before_write=before_write,
    )
