"""siem_export: SIEM export-connector destination CRUD + delivery worker for
`siem_export_destinations`/`siem_export_state` (v9.13.0 UI-83, engineering
plan row UI-83, `docs/superpowers/plans/2026-08-09-cortex-ui-engineering-plan.md`
line ~381: "Export-connector delivery worker (cursor/backoff per
destination, at-least-once, §7.3) + credential handling via OS keyring
reference (§7.4, extends the existing pepper mechanism)." Tier 3 -- "credential
handling + a new outbound network path.")

Governing documents:
  - `docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
    §6.3 (capability classes -- `mutate`, and the targeted step-up proviso
    below), §8.1 (SIEM export amendment -- the full outbound-exception scope
    this module implements), §10 (Telemetry capability row), §24 (the
    amendment record; §24.4 assigns this task **C1** and **C4**).
  - `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
    §4.3-4.5 (gap honesty, retention, at-least-once delivery semantics),
    §7.2-7.6 (severity mapping, cursors/dedupe, credentials, transport
    security, consent).
  - `audits/2026-08-10-sukuna-siem-export-amendment-review.md` condition
    **C1** (AR-01: keyring service distinct from `dzp-cortex`, account
    namespaced by BOTH `install_id` and `destination_id`, never a bare
    literal like `"default"` -- the 2026-08-10 18:26 UTC keyring-collision
    incident this condition responds to directly), condition **C4** (AR-04:
    extend the `system.telemetry_gap` honesty mechanism to a lagging export
    destination's cursor against local-retention eviction), and the
    `SEC-SIEM-9.13.0-017` ruling (§5 of that review): destination
    configuration is `mutate`, PLUS a targeted fresh-password
    re-verification -- the first of the four `break_glass` gates, taken
    singly -- on exactly three transitions: create, enable, and
    change-endpoint-or-credential. Disable and any other field edit stay
    ordinary `mutate` with no added friction. A fourth
    (v9.13.1) is turning certificate checking off, see `update_needs_step_up()`.
  - `cortex/control/siem_purge.py` (UI-88) -- the `PurgeConfirmationToken`/
    `PurgeResult` typed-refusal shape this module's own
    `StepUpConfirmationToken`/`DestinationMutationResult` and
    `DeliveryReport` deliberately mirror: "never raises for an expected
    failure," a structural-only gate that cannot itself verify a password
    (that is UI-19's future job), and a prominent, disclosed judgment-call
    section for the one genuinely ambiguous design question this module
    had to resolve on its own (the export-gap resume strategy, see below).
  - `cortex/control/mirror.py` (UI-08) -- `compute_backoff_seconds()`
    (imported and reused directly, not reinvented -- SIEM design §7.3:
    "analogous in shape to `mirror_outbox`'s retry-with-backoff pattern,
    reused rather than invented") and the injected-`clock` testability
    pattern this module's own `deliver_pending()` follows identically.
  - `cortex/crypto.py` -- `KEYRING_SERVICE`/`_keyring_get`/`_keyring_set`,
    the mechanism this module's OWN keyring functions below are a
    disclosed, DELIBERATELY NOT-SHARED sibling of (see "CREDENTIAL STORAGE"
    below for why sharing the mechanism, per SIEM design §7.4's literal
    text, does NOT mean sharing the service identifier).
  - `cortex/control/owner_identity.py` -- `_generate_pepper()`'s
    per-enrollment opaque keyring ACCOUNT precedent (`os.urandom(16).hex()`
    account names under the SAME `dzp-cortex` service) -- this module's own
    namespacing goes one step further per C1's explicit requirement: a
    DISTINCT service, not merely a distinct account, because C1 names the
    Cortex pepper itself as the second secret class this mechanism must
    never collide with.

===========================================================================
CREDENTIAL STORAGE -- why this module has its OWN KEYRING_SERVICE, never
importing/reusing `cortex.crypto.KEYRING_SERVICE` (C1, AR-01)
===========================================================================
SIEM design §7.4's literal text: "the actual secret material lives in the OS
credential store, using the SAME MECHANISM already established for the
Cortex encryption pepper... extended to a new use, not invented fresh." Read
naively, "same mechanism" could mean "same `keyring.set_password(SERVICE,
account, value)` calling convention" OR "same literal `SERVICE` string." AR-01
resolves this ambiguity with direct, dated evidence, not by interpretation
alone: the 2026-08-10 18:26 UTC incident (`.dzp-domain/domain.record.md`)
overwrote a live production Cortex encryption key because `crypto.py`'s own
account name was the bare literal `"default"`, unscoped by install --
`cortex.crypto.KEYRING_SERVICE = "dzp-cortex"` is a SHARED service string
with, historically, an under-namespaced account convention. C1's own text
is unambiguous on this exact point: "The keyring SERVICE identifier is
DISTINCT from the one the Cortex encryption pepper... uses" (governing §8.1).
"Same mechanism" therefore means the CALLING CONVENTION (this module's own
`_keyring_get`/`_keyring_set` below are a structural, line-for-line mirror
of `crypto.py`'s two functions -- same signature shape, same
try/except-swallow-on-read semantics) -- NOT the literal service string.
`KEYRING_SERVICE = "dzp-siem"` below is a NEW, distinct string, verified
directly against `cortex.crypto.KEYRING_SERVICE` by
`TestKeyringNamespacing::test_service_is_distinct_from_cortex_pepper_service`
(a live cross-module inequality assertion, not merely a hard-coded literal
comparison that could silently drift if either constant changed).

`credential_account(install_id, destination_id)` below does not simply
concatenate the two ids with a separator character (e.g. `f"siem-{install_id}
-{destination_id}"`) -- a separator-joined string is collision-prone whenever
either input can itself contain the separator (`install_id="ab"`,
`destination_id="c"` collides with `install_id="a"`, `destination_id="bc"`
under a naive `"-"`.join). Instead it hashes a LENGTH-PREFIXED encoding
(`f"{len(install_id)}:{install_id}:{destination_id}"`, SHA-256) -- the
classic length-prefixing technique that makes the encoding injective
regardless of what characters either input contains, so the "no two (install,
destination) pairs can ever resolve to the same tuple" build-enforced test
(C1's own text) holds structurally, not merely for the two ID SHAPES this
project happens to use today (a 12-hex-char `install_id` and a UUID4
`destination_id` are, in practice, already collision-safe under a naive join
-- this module does not rely on that being true forever).

EVERY test in `tests/brain/test_siem_export.py` that exercises
`credential_account`/`store_credential`/`resolve_credential`/create-or-update
-with-a-credential MOCKS `_keyring_get`/`_keyring_set` (an autouse fixture
enforces this for the whole test module -- see that file's own header) --
the real `keyring` package is NEVER imported at this module's top level
(only inside the two functions' own bodies, exactly like `crypto.py`'s
identical pattern), and `TestKeyringNamespacing::
test_module_never_imports_real_keyring_at_top_level` source-inspects this
file to prove it structurally, not merely by convention (C1: "every test
exercising `credential_ref` set/export/rotate mocks the keyring rather than
calling the real OS credential store").

===========================================================================
STEP-UP CONFIRMATION -- structural only, per the `SEC-SIEM-9.13.0-017`
ruling (dormant, mirrors UI-88's own confirmation-token discipline)
===========================================================================
Neither `UI-19` (authorization/step-up enforcement) nor `UI-84` (the owner-
facing opt-in UX that will actually collect a fresh password re-verification)
exists yet -- both are later phases (this task's own dispatch: "typed
confirmation-token parameters documented for the future UI-84 settings
screen + UI-19 auth; dormant now"). This module cannot perform real password
re-verification -- that requires the owner-identity store and a live
authorization session this backend capability has no business reaching into
(the same RISK REGISTER ITEM 3 discipline `siem_purge.py` already
establishes for its own confirmation token).

What this module CAN and DOES enforce, structurally, per the Sukuna review's
own ruling (governing §8.1, §24; NOT the full four-gate `break_glass`
bundle -- "the first of the four gates, taken singly"): `create_destination()`
always requires a well-formed `StepUpConfirmationToken`; `enable_destination()`
requires one; `update_destination()` requires one ONLY when the caller is
changing `endpoint` or `credential_secret` (the two fields the ruling names
as "expand[ing] a standing egress path"). `disable_destination()` and any
other field-only `update_destination()` call require NO token -- disabling
or narrowing a destination is risk-REDUCING, and the ruling is explicit that
adding friction to the safer direction is "the wrong lesson to teach an
owner who is trying to turn something off."

A missing, wrong-shaped, or structurally incomplete token is a REFUSAL
(`DestinationMutationResult(ok=False, refusal_reason=...)`), never an
exception -- the same "expected failure, not a crash" convention
`siem_purge.PurgeResult` already establishes. Temporal freshness ("was the
password verified within the last N minutes") is explicitly OUT OF SCOPE for
this module, exactly as `siem_purge.py`'s own docstring discloses for its
own token -- UI-19's future runtime responsibility.

===========================================================================
DELIVERY -- cursor advance ONLY on confirmed delivery, fail-soft, at-least-
once (SIEM design §4.5/§7.3)
===========================================================================
`deliver_pending()` walks `siem_events` rows strictly newer than the
destination's own `siem_export_state.last_exported_event_id`, ordered by
`insert_seq` -- a durable, monotonic, never-reused row-insertion-order
counter (schema v3, `cortex/control/store.py::
_migrate_v3_add_siem_insert_seq()`), NOT by `occurred_at` (`BUG-SIEMEXPORT-
9.13.0-SIEMCURSOR-001`, DESIGN-001, 2026-08-12 Toji audit, HIGH remediation
-- see that migration's own docstring and `audit.py::_next_insert_seq()`'s
docstring for the full rationale). `occurred_at` is caller-supplied EVENT
TIME, not insertion order -- the telemetry ingester deliberately backfills
OLDER `occurred_at` values as a NORMAL startup condition (SIEM design §4.2
"BACKFILL-ON-STARTUP"), so an `occurred_at`-ordered cursor predicate
permanently skipped any such backfilled row once the cursor had already
advanced past a numerically-later timestamp. `insert_seq` has no such
failure mode: it reflects when a row was durably written, never when its
caller claims the underlying event occurred, so a later-inserted row is
NEVER "before" an earlier-inserted one regardless of either row's
`occurred_at` value. Each selected row is serialized via
`siem_serialize.serialize_event()` (UI-82, unmodified -- `insert_seq` is
never one of that module's declared per-format field tuples, so it is never
exported to a destination), and calls an INJECTED `sender` callable
(defaults to `default_sender`, a real TCP+TLS socket writer using only
stdlib `ssl`/`socket` -- no new dependency). The cursor
(`siem_export_state.last_exported_event_id`) advances ONE ROW AT A TIME,
ONLY after that row's `sender()` call returns without raising -- never in a
batch, never optimistically. The FIRST send failure in a pass stops that
pass immediately (no skip-ahead): skipping past a failed row without
redelivering it would silently break the at-least-once guarantee SIEM
design §4.5/§7.3 requires for exactly this hop.

Every exception `sender()` raises (connection refused, TLS handshake
failure, timeout, DNS failure, anything) is caught HERE and converted into
`DeliveryReport(ok=False, last_error=...)` -- never re-raised. This is the
SAME fail-soft contract SIEM design §5.4 states for EVERY other emission
point in this pipeline ("the emitter never raises past its own call...
under any failure"), extended to the one new place in this pipeline that can
fail for a reason entirely outside this machine's control: a destination
being down, slow, or misconfigured. `last_error` NEVER carries the raw
exception's own string representation -- only `type(exc).__name__` -- so a
future exception message that happened to echo back part of an `endpoint`
URL or a TLS library's own verbose error text can never become a credential-
adjacent information leak in a field this module's own tests sweep for
`SEC-SIEM-9.13.0-008` (see the module docstring section below).

Bounded backoff reuses `mirror.compute_backoff_seconds()` directly (SIEM
design §7.3: "analogous in shape to `mirror_outbox`'s retry-with-backoff
pattern, reused rather than invented") against `siem_export_state.
consecutive_failures`/`last_attempt_at`, gated by an INJECTED `clock`
callable exactly like `mirror.py`'s own `project_profile`/`drain_outbox` --
no `time.sleep` exists anywhere in this module, so backoff-elapsed decisions
are fully deterministic in tests.

===========================================================================
EXPORT-GAP HONESTY (C4) -- a disclosed judgment call, not a literal reading
of any single source
===========================================================================
No source cited above specifies the EXACT mechanical signal this module
should use to detect "local retention evicted a row this destination's
cursor had not yet reached" -- SIEM design §4.3's own mechanism (a
`system.telemetry_gap` event fired BY THE EVICTOR, at eviction time) belongs
to a DIFFERENT component (the Tier-1-to-Tier-2 ingester, `telemetry_ingest.py`)
that has direct knowledge of what it is about to evict. This module has no
such vantage point: no `siem_events` retention-eviction task exists yet in
this codebase (§4.4's 90-day/50,000-event FIFO cap is a DESIGNED, not yet
IMPLEMENTED, mechanism as of v9.13.0), so there is nothing for a "fire at
eviction time" hook to attach to today, and building one would be
out-of-scope schema/DDL work this task's dispatch does not authorize
("closed-envelope DDL untouched").

**Resolution adopted (disclosed for Megumi's review, not silently
engineered around):** this module detects the SAME underlying condition
from the DELIVERY side instead, which requires no new hook and works
identically regardless of WHY the cursor's anchor row is gone (ordinary
retention eviction once that mechanism ships, OR an authorized
`system.ledger_purged` purge, UI-88 -- both leave the exact same forensic
trace). Before each delivery pass, if the destination's own
`last_exported_event_id` is set, this module calls `audit.get_event()` for
that exact id. If it returns `None`, the anchor is gone: the pass records a
`system.export_gap` event (a DECLARED SIBLING type to `system.
telemetry_gap`, not a reuse of it -- see `audit.py`'s own comment at that
type's declaration for why a sibling rather than a shared type keeps the two
failure SITES independently distinguishable), then resumes delivery from the
EARLIEST SURVIVING row in the whole table (i.e., the cursor is treated, for
this pass's query only, as if it had never been set) -- NOT from "the next
row after wherever the gap was," because this module cannot know how many
rows were lost between the evicted anchor and the next surviving one.

**Consequence, disclosed:** a gap-triggered resume MAY redeliver events this
destination already received before the gap (any surviving row older than
the evicted anchor that this destination's cursor had, in fact, already
passed). This is DELIBERATE, not an oversight -- SIEM design §4.5's own
"at-least-once, everywhere" choice, made "deliberately over at-most-once
per §2.3's dedupe-over-blind-spot reasoning," is exactly the guarantee that
makes this safe: `event_id` is the stable cross-hop dedupe key
(`SEC-SIEM-9.13.0-007`) a receiving SIEM is already expected to use, so a
redelivered already-seen event is a no-op downstream, never a duplicate
finding. The alternative -- silently resuming from "whatever's next" and
risking under-counting an unknown loss -- is exactly the failure mode C4
exists to close. Bounded, too: the worst case is re-sending everything
currently surviving in `siem_events` (capped by §4.4's own retention
ceiling, once that mechanism ships), the same order-of-magnitude blast
radius `telemetry_ingest.py`'s own full-reread-every-pass design already
accepts for an analogous reason (its own module docstring: "acceptable ONLY
because the file is itself capped").

===========================================================================
NO WIRING -- backend-only, per dispatch (matches UI-88's own disclosure)
===========================================================================
This module is deliberately NOT wired into any CLI, any `cortex_ui/facade/`
module, any scheduler, or any authorization layer. `cortex_ui/facade/
__init__.py`'s own package docstring already discloses that the SIEM/
telemetry facade domain is intentionally absent from the Phase-1 (`UI-02`)
`MODULES` manifest ("belongs to the Phase-2.6 track (UI-70..UI-88)") -- the
CONCRETE mechanism enforcing that boundary,
`tests/cortex_ui/test_facade_contract.py::TestModulesManifest::
test_no_stray_undeclared_facade_modules`, is untouched by this task. No
scheduler exists yet to call `deliver_pending()` repeatedly and drain a
backlog across many calls -- that is a genuine, disclosed follow-up gap for
whichever future task builds the export-connector status view/scheduler
(UI-84/UI-81), not silently absorbed here.

RISK REGISTER ITEM 3: this module never imports `store.py`'s `brain.db`
engine, opens a `brain.db` connection, or depends on the vector/embedding
stack. It operates purely on the `sqlite3.Connection` its caller already
opened against `control.db`, exactly like `audit.py`/`siem_purge.py`/
`audit_chain.py`/`mirror.py`. Its only genuinely new I/O surface is the
outbound TCP+TLS socket `default_sender()` opens -- the system's first
voluntary outbound network channel (governing §8.1) -- entirely separate
from, and never touching, `brain.db`/`control.db`'s own file I/O.
"""
from __future__ import annotations

import hashlib
import socket
import ssl
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from ..errors import SiemExportError, SiemExportValidationError
from . import audit as _audit
from . import mirror as _mirror
from . import siem_serialize as _siem_serialize

# ---------------------------------------------------------------------------
# Credential storage (C1, SEC-SIEM-9.13.0-008) -- see module docstring
# "CREDENTIAL STORAGE" for the full rationale.
# ---------------------------------------------------------------------------

# DISTINCT from `cortex.crypto.KEYRING_SERVICE` ("dzp-cortex") -- see module
# docstring. Verified live, not just by literal-string inspection, by
# `TestKeyringNamespacing::test_service_is_distinct_from_cortex_pepper_service`.
KEYRING_SERVICE = "dzp-siem"


def _keyring_get(account: str) -> "str | None":
    """Return the cached credential secret from the OS keystore, or `None`
    on any failure. Structural mirror of `cortex.crypto._keyring_get` --
    same signature shape, same swallow-and-return-None-on-any-failure
    semantics -- using THIS module's own `KEYRING_SERVICE`, never
    `cortex.crypto.KEYRING_SERVICE`."""
    try:
        import keyring  # deferred import -- never at module top level
        return keyring.get_password(KEYRING_SERVICE, account)
    except Exception:
        return None


def _keyring_set(account: str, value: str) -> None:
    """Store a credential secret in the OS keystore. Raises if `keyring` is
    absent or the backend refuses the write -- callers (`store_credential`)
    convert this into a `SiemExportError`, never a silent no-op, because an
    export destination silently missing its credential is a real operational
    failure, not a documented degraded fallback (unlike
    `owner_identity._generate_pepper()`'s OWN silent-fallback choice, which
    is correct for an OPTIONAL pepper -- a SIEM credential the owner
    explicitly configured is not optional in the same sense)."""
    from .. import crypto as _crypto  # deferred: SEC-KEYRINGGUARDCWD-9.13.0-P2-001

    _crypto.refuse_real_keyring_without_test_guards()
    import keyring  # deferred import -- never at module top level
    keyring.set_password(KEYRING_SERVICE, account, value)


def credential_account(install_id: str, destination_id: str) -> str:
    """Deterministic, collision-resistant OS-keyring ACCOUNT name for a
    given (install, destination) pair -- see module docstring for why this
    is a length-prefixed SHA-256 digest rather than a naive separator-joined
    string. NEVER a bare literal like `"default"` (C1's own explicit
    prohibition, directly responding to the 2026-08-10 keyring-collision
    incident)."""
    if not isinstance(install_id, str) or not install_id:
        raise SiemExportValidationError("install_id must be a non-empty string")
    if not isinstance(destination_id, str) or not destination_id:
        raise SiemExportValidationError("destination_id must be a non-empty string")
    digest = hashlib.sha256(
        f"{len(install_id)}:{install_id}:{destination_id}".encode("utf-8")
    ).hexdigest()
    return f"siem-{digest}"


def store_credential(install_id: str, destination_id: str, secret: str) -> str:
    """Store `secret` under this (install, destination)'s own namespaced
    keyring account and return the opaque `credential_ref` value safe to
    persist in `control.db::siem_export_destinations.credential_ref` (the
    account name itself -- opaque, never the secret, SEC-SIEM-9.13.0-008).

    Raises `SiemExportError` (never the raw underlying exception, and never
    including `secret` or the raw exception text in the message -- only
    `type(exc).__name__`) if the OS keyring is unavailable or refuses the
    write."""
    if not isinstance(secret, str) or not secret:
        raise SiemExportValidationError("credential secret must be a non-empty string")
    account = credential_account(install_id, destination_id)
    try:
        _keyring_set(account, secret)
    except Exception as exc:
        raise SiemExportError(
            f"failed to store SIEM export credential in OS keyring "
            f"({type(exc).__name__})"
        ) from exc
    return account


def resolve_credential(credential_ref: "str | None") -> "str | None":
    """Best-effort credential fetch by `credential_ref` (the OS-keyring
    account name previously returned by `store_credential`). `None` if
    `credential_ref` is falsy OR the keyring lookup fails/misses --
    "unavailable" is never distinguished from "not configured" at this
    layer (mirrors `crypto._keyring_get`'s own documented behavior)."""
    if not credential_ref:
        return None
    return _keyring_get(credential_ref)


# ---------------------------------------------------------------------------
# Step-up confirmation (SEC-SIEM-9.13.0-017 ruling) -- structural only, see
# module docstring "STEP-UP CONFIRMATION."
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StepUpConfirmationToken:
    """Typed evidence that a fresh password re-verification (the first of
    governing §6.3's four `break_glass` gates, taken singly per the Sukuna
    review's `SEC-SIEM-9.13.0-017` ruling) was completed BEFORE this token
    was constructed. This module validates STRUCTURAL well-formedness only
    -- see module docstring; it never itself verifies a password.

    `fresh_password_verified_at`: RFC 3339 UTC instant of the
        re-verification -- UI-19's future job to populate honestly; this
        module only checks it is a non-empty string.
    `issued_by_install_id`: must match the `install_id` the mutation call
        itself is made under -- defense in depth, cheap to check, the same
        pattern `siem_purge.PurgeConfirmationToken.issued_by_install_id`
        already establishes.
    """

    fresh_password_verified_at: str
    issued_by_install_id: str


@dataclass(frozen=True)
class DestinationMutationResult:
    """Typed result every destination CRUD mutation returns for the
    step-up-refusal path -- never an exception for a missing/malformed
    token (see module docstring). `ok=False` with a non-`None`
    `refusal_reason` means the mutation was REFUSED before any write;
    `ok=True` means it was applied."""

    ok: bool
    destination_id: "str | None"
    refusal_reason: "str | None"


def _reject_step_up(token, install_id: str) -> "str | None":
    if not isinstance(token, StepUpConfirmationToken):
        return (
            "step_up must be a StepUpConfirmationToken instance constructed "
            "by the UI-19/UI-84 authorization layer after a fresh password "
            "re-verification"
        )
    if (
        not isinstance(token.fresh_password_verified_at, str)
        or not token.fresh_password_verified_at
    ):
        return "step_up.fresh_password_verified_at must be a non-empty string"
    if not isinstance(token.issued_by_install_id, str) or not token.issued_by_install_id:
        return "step_up.issued_by_install_id must be a non-empty string"
    if token.issued_by_install_id != install_id:
        return (
            "step_up.issued_by_install_id does not match the install_id this "
            "mutation is being executed under"
        )
    return None


# ---------------------------------------------------------------------------
# Destination CRUD (`mutate`, governing §6.3/§8.1/§24)
# ---------------------------------------------------------------------------

_MIN_SEVERITY_ORDER = {"info": 0, "warning": 1, "error": 2, "critical": 3}


def _validate_type(type_: str) -> str:
    if type_ not in _siem_serialize.SUPPORTED_FORMATS:
        raise SiemExportValidationError(
            f"type must be one of {_siem_serialize.SUPPORTED_FORMATS!r}, got {type_!r}"
        )
    return type_


def _parse_endpoint(endpoint: str) -> "tuple[str, int]":
    """`host:port` shape -- structural parse only. Address-CLASS validation
    (loopback/link-local/cloud-metadata refusal, C2) is explicitly UI-84's
    scope, not this module's -- see module docstring; this function accepts
    any syntactically well-formed host:port pair, including
    `127.0.0.1:<port>` (a legitimate local test collector, governing §8.1's
    own carve-out)."""
    if not isinstance(endpoint, str) or not endpoint:
        raise SiemExportValidationError("endpoint must be a non-empty string")
    if ":" not in endpoint:
        raise SiemExportValidationError(
            "endpoint must be shaped 'host:port' (endpoint address-class "
            "validation, C2, is UI-84's scope, not this module's)"
        )
    host, _, port_str = endpoint.rpartition(":")
    if not host:
        raise SiemExportValidationError("endpoint must include a non-empty host")
    try:
        port = int(port_str)
    except ValueError:
        raise SiemExportValidationError("endpoint port must be an integer")
    if not (1 <= port <= 65535):
        raise SiemExportValidationError("endpoint port must be in 1..65535")
    return host, port


def _validate_min_severity(value) -> "str | None":
    if value is None:
        return None
    if value not in _MIN_SEVERITY_ORDER:
        raise SiemExportValidationError(
            f"min_severity must be one of {sorted(_MIN_SEVERITY_ORDER)!r} or "
            f"None, got {value!r}"
        )
    return value


def _validate_event_classes(value) -> "str | None":
    if value is None:
        return None
    classes = list(value)
    if not classes:
        return None
    for c in classes:
        if c not in _audit.EVENT_CLASSES:
            raise SiemExportValidationError(
                f"event_classes entries must be a subset of "
                f"{sorted(_audit.EVENT_CLASSES)!r}, got {c!r}"
            )
    return ",".join(sorted(set(classes)))


def _utc_now_iso(instant: "datetime | None" = None) -> str:
    moment = instant if instant is not None else datetime.now(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _row_to_dict(row: "sqlite3.Row | None") -> "dict | None":
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def get_destination(conn: sqlite3.Connection, destination_id: str) -> "dict | None":
    row = conn.execute(
        "SELECT * FROM siem_export_destinations WHERE destination_id = ?",
        (destination_id,),
    ).fetchone()
    return _row_to_dict(row)


def list_destinations(conn: sqlite3.Connection) -> "list[dict]":
    rows = conn.execute(
        "SELECT * FROM siem_export_destinations ORDER BY created_at, destination_id"
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def _get_export_state(conn: sqlite3.Connection, destination_id: str) -> dict:
    row = conn.execute(
        "SELECT * FROM siem_export_state WHERE destination_id = ?",
        (destination_id,),
    ).fetchone()
    if row is None:
        # Defensive default -- every destination created via
        # create_destination() below gets a state row in the same
        # transaction, so this branch is unreachable via this module's own
        # public API, but a fresh/never-attempted cursor state is a normal,
        # non-error condition either way (mirrors mirror.py's own "a fresh
        # row is due at 0.0" convention).
        return {
            "destination_id": destination_id,
            "last_exported_event_id": None,
            "last_attempt_at": None,
            "last_success_at": None,
            "consecutive_failures": 0,
        }
    return _row_to_dict(row)


def create_destination(
    conn: sqlite3.Connection,
    *,
    step_up,
    install_id: str,
    type: str,
    endpoint: str,
    credential_secret: "str | None" = None,
    tls_verify: bool = True,
    min_severity: "str | None" = None,
    event_classes: "list[str] | None" = None,
    enabled: bool = False,
    destination_id: "str | None" = None,
) -> DestinationMutationResult:
    """Create a new export destination. ALWAYS requires a well-formed
    `StepUpConfirmationToken` (governing §8.1/§24: "creating a destination...
    require[s] a fresh password re-verification"), regardless of the
    `enabled` value passed -- creating a dormant, disabled destination still
    creates the standing egress path the ruling is concerned with."""
    refusal = _reject_step_up(step_up, install_id)
    if refusal is not None:
        return DestinationMutationResult(ok=False, destination_id=None, refusal_reason=refusal)

    type = _validate_type(type)
    _parse_endpoint(endpoint)  # structural validation only; value stored as-is
    min_severity = _validate_min_severity(min_severity)
    event_classes_text = _validate_event_classes(event_classes)
    if not isinstance(tls_verify, bool):
        raise SiemExportValidationError("tls_verify must be a bool")
    if not isinstance(enabled, bool):
        raise SiemExportValidationError("enabled must be a bool")

    dest_id = destination_id or str(uuid.uuid4())
    credential_ref = (
        credential_account(install_id, dest_id) if credential_secret is not None else None
    )

    now = _utc_now_iso()
    with conn:
        conn.execute(
            "INSERT INTO siem_export_destinations "
            "(destination_id, type, endpoint, credential_ref, tls_verify, "
            " min_severity, event_classes, enabled, created_at, last_used_at, "
            " last_error) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
            (
                dest_id,
                type,
                endpoint,
                credential_ref,
                1 if tls_verify else 0,
                min_severity,
                event_classes_text,
                1 if enabled else 0,
                now,
            ),
        )
        conn.execute(
            "INSERT INTO siem_export_state "
            "(destination_id, last_exported_event_id, last_attempt_at, "
            " last_success_at, consecutive_failures) "
            "VALUES (?, NULL, NULL, NULL, 0)",
            (dest_id,),
        )
        if credential_secret is not None:
            store_credential(install_id, dest_id, credential_secret)
    return DestinationMutationResult(ok=True, destination_id=dest_id, refusal_reason=None)


def _require_existing(conn: sqlite3.Connection, destination_id: str) -> dict:
    dest = get_destination(conn, destination_id)
    if dest is None:
        raise SiemExportValidationError(f"unknown destination_id {destination_id!r}")
    return dest


def enable_destination(
    conn: sqlite3.Connection, destination_id: str, *, step_up, install_id: str
) -> DestinationMutationResult:
    """Enable a previously-disabled destination. ALWAYS requires a
    well-formed `StepUpConfirmationToken` (governing §8.1/§24: "enabling a
    disabled destination... require[s] a fresh password re-verification")."""
    _require_existing(conn, destination_id)
    refusal = _reject_step_up(step_up, install_id)
    if refusal is not None:
        return DestinationMutationResult(
            ok=False, destination_id=destination_id, refusal_reason=refusal
        )
    conn.execute(
        "UPDATE siem_export_destinations SET enabled = 1 WHERE destination_id = ?",
        (destination_id,),
    )
    conn.commit()
    return DestinationMutationResult(ok=True, destination_id=destination_id, refusal_reason=None)


def disable_destination(
    conn: sqlite3.Connection, destination_id: str, *, install_id: str
) -> DestinationMutationResult:
    """Disable a destination. Ordinary `mutate`, no step-up required
    (governing §8.1/§24: "Disabling a destination... remain[s] ordinary
    `mutate`" -- risk-reducing directions never gain friction)."""
    _require_existing(conn, destination_id)
    conn.execute(
        "UPDATE siem_export_destinations SET enabled = 0 WHERE destination_id = ?",
        (destination_id,),
    )
    conn.commit()
    return DestinationMutationResult(ok=True, destination_id=destination_id, refusal_reason=None)


def update_needs_step_up(
    *,
    endpoint: "str | None" = None,
    credential_secret: "str | None" = None,
    tls_verify: "bool | None" = None,
) -> bool:
    """True when an update needs a fresh password confirmation: a new
    `endpoint`, a new credential, or `tls_verify=False`. Without certificate
    checking, anyone on the network path can pose as the destination, so
    turning it off exposes the same data a new address would.

    The stored value is deliberately not consulted: "off" always needs the
    confirmation, so no other request can change the row between the check and
    the write. Turning the check on is risk-reducing and never needs it. The
    route and `update_destination()` both use this one rule."""
    return endpoint is not None or credential_secret is not None or tls_verify is False


def update_destination(
    conn: sqlite3.Connection,
    destination_id: str,
    *,
    install_id: str,
    step_up=None,
    endpoint: "str | None" = None,
    credential_secret: "str | None" = None,
    tls_verify: "bool | None" = None,
    min_severity: "str | None" = ...,
    event_classes: "list[str] | None" = ...,
) -> DestinationMutationResult:
    """Update an existing destination. `endpoint`/`credential_secret`
    changes ALWAYS require a well-formed `StepUpConfirmationToken`
    (governing §8.1/§24: "changing an existing destination's `endpoint` or
    `credential_ref`... require[s] a fresh password re-verification"), and so
    does `tls_verify=False` (see `update_needs_step_up()`). `tls_verify=True`,
    `min_severity` and `event_classes` are ordinary `mutate` with no added
    friction.

    `min_severity`/`event_classes` use the sentinel default `...` (not
    `None`) so "explicitly clear this field" (`None`) is distinguishable
    from "leave this field unchanged" (omitted) -- `endpoint`/
    `credential_secret`/`tls_verify` have no legitimate "clear to nothing"
    meaning, so `None` (their own default) already means "unchanged" for
    those three."""
    _require_existing(conn, destination_id)

    if tls_verify is not None and not isinstance(tls_verify, bool):
        raise SiemExportValidationError("tls_verify must be a bool")
    if update_needs_step_up(endpoint=endpoint, credential_secret=credential_secret, tls_verify=tls_verify):
        refusal = _reject_step_up(step_up, install_id)
        if refusal is not None:
            return DestinationMutationResult(
                ok=False, destination_id=destination_id, refusal_reason=refusal
            )

    fields: dict = {}
    if endpoint is not None:
        _parse_endpoint(endpoint)
        fields["endpoint"] = endpoint
    if tls_verify is not None:
        fields["tls_verify"] = 1 if tls_verify else 0
    if min_severity is not ...:
        fields["min_severity"] = _validate_min_severity(min_severity)
    if event_classes is not ...:
        fields["event_classes"] = _validate_event_classes(event_classes)
    if credential_secret is not None:
        fields["credential_ref"] = credential_account(install_id, destination_id)

    if not fields:
        return DestinationMutationResult(ok=True, destination_id=destination_id, refusal_reason=None)

    set_clause = ", ".join(f"{k} = ?" for k in fields)
    # The keyring write cannot be rolled back by SQLite. Stage the validated
    # settings first, and roll them back if the keyring refuses the credential.
    with conn:
        conn.execute(
            f"UPDATE siem_export_destinations SET {set_clause} WHERE destination_id = ?",
            (*fields.values(), destination_id),
        )
        if credential_secret is not None:
            store_credential(install_id, destination_id, credential_secret)
    return DestinationMutationResult(ok=True, destination_id=destination_id, refusal_reason=None)


# ---------------------------------------------------------------------------
# Transport -- TCP+TLS via stdlib `ssl`/`socket` only (governing §8.1: "TLS
# is mandatory for every TCP-based destination"). No new dependency.
# ---------------------------------------------------------------------------

DEFAULT_SEND_TIMEOUT_SECONDS = 5.0


def default_sender(
    endpoint: str,
    payload: bytes,
    *,
    tls_verify: bool = True,
    timeout: float = DEFAULT_SEND_TIMEOUT_SECONDS,
) -> None:
    """Open a TCP connection to `endpoint` (`host:port`), negotiate TLS, and
    send `payload`. Raises on ANY failure (connection refused, TLS handshake
    failure, timeout, DNS failure) -- the caller (`deliver_pending`) is the
    fail-soft boundary, not this function (module docstring "DELIVERY").

    `tls_verify=False` disables certificate validation (governing §8.1: "a
    persistent, un-dismissable indicator... for as long as that
    configuration holds" -- surfacing that indicator is UI-81/UI-84's scope;
    this function only implements the mechanical override, honestly, per
    the `tls_verify` flag this module's own CRUD layer already persists on
    the destination row). Certificate validation stays ON by default,
    matching governing §7.5.

    This function's only job is to move bytes -- it does not attempt HTTP
    semantics, HEC auth headers, or syslog-specific framing decisions; every
    format's own wire framing (including `to_syslog()`'s octet-counting) is
    already complete inside the `payload` bytes this function receives
    (UI-82). `credential_ref`/`resolve_credential()` are NOT consulted by
    this function -- a raw TCP+TLS socket has no credential-bearing
    handshake step beyond TLS itself; `credential_ref` exists for a future
    HTTP/HEC-style sender this task's dispatch does not build.

    GRACEFUL-SHUTDOWN FIX (found empirically during this task's own TDD, not
    anticipated by the dispatch, disclosed here): an SSL socket's plain
    `close()` (what a bare `with ... as tls_sock:` block issues on exit) is
    an ABRUPT close -- it does not send a TLS `close_notify` alert first. On
    at least one real loopback TLS round-trip observed during this task's
    own test development, that abrupt close raced the receiving peer's own
    `recv()`, which saw the connection torn down before it had fully
    delivered the already-sent-and-ACKed application data up through the
    TLS record layer, raising `ConnectionAbortedError` on the SERVER side
    even though every byte had already reached the OS socket buffer.
    Calling `tls_sock.unwrap()` BEFORE closing forces a proper TLS-level
    flush and sends `close_notify`, closing the race. `unwrap()` itself is
    allowed to fail here (a fire-and-forget sender has no peer response to
    wait for, and some peers -- including this project's own test server --
    never send their own `close_notify` back) -- that failure is swallowed
    deliberately: it reflects only whether the GRACEFUL half of the
    shutdown handshake completed, never whether `payload` was delivered
    (which `sendall()` above already confirmed by returning without
    raising). See `tests/brain/test_siem_export.py::
    TestDefaultSenderRealTransport::
    test_default_sender_delivers_bytes_over_real_tls_loopback` for the
    real-transport regression test this fix makes pass.
    """
    host, port = _parse_endpoint(endpoint)
    context = ssl.create_default_context()
    if not tls_verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as raw_sock:
        tls_sock = context.wrap_socket(raw_sock, server_hostname=host if tls_verify else None)
        try:
            tls_sock.sendall(payload)
            try:
                tls_sock.unwrap()
            except Exception:
                pass  # graceful close_notify handshake is best-effort only
        finally:
            tls_sock.close()


# ---------------------------------------------------------------------------
# Delivery worker (§7.3, §4.5, C4) -- see module docstring "DELIVERY" and
# "EXPORT-GAP HONESTY."
# ---------------------------------------------------------------------------

EXPORT_GAP_TYPE = "system.export_gap"


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc_iso(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class DeliveryReport:
    """Typed result every `deliver_pending()` call returns -- NEVER raises
    for a sender failure or a backoff-window-not-elapsed no-op (module
    docstring "DELIVERY"). `refusal_reason` is set only for the two
    "did not even attempt a send" cases (unknown/disabled destination,
    backoff window not yet elapsed) -- a genuine send failure is reported
    via `last_error`, not `refusal_reason`, because a failure IS an
    attempt, unlike a refusal."""

    ok: bool
    destination_id: str
    attempted: int
    delivered: int
    gap_detected: bool
    last_error: "str | None"
    refusal_reason: "str | None"


def _build_gap_reason(destination_id: str, evicted_event_id: str) -> str:
    return (
        f"export gap: destination {destination_id} cursor anchor "
        f"{evicted_event_id} no longer present in siem_events (evicted); "
        f"resuming from earliest surviving row"
    )


def _fetch_events_after(
    conn: sqlite3.Connection, cursor_anchor: "dict | None", dest: dict, *, limit: int
) -> "list[dict]":
    """BUG-SIEMEXPORT-9.13.0-SIEMCURSOR-001 (DESIGN-001 remediation): the
    cursor predicate compares `insert_seq` -- a durable, monotonic,
    never-reused row-insertion-order counter -- NOT `occurred_at`/`event_id`.
    See this module's own docstring "DELIVERY" section for the full
    rationale (occurred_at is caller-supplied event time, not insertion
    order, and the telemetry ingester deliberately backfills older values)."""
    clauses = []
    params: list = []
    if cursor_anchor is not None:
        clauses.append("insert_seq > ?")
        params.append(cursor_anchor["insert_seq"])
    min_severity = dest.get("min_severity")
    if min_severity:
        floor = _MIN_SEVERITY_ORDER[min_severity]
        allowed = [s for s, o in _MIN_SEVERITY_ORDER.items() if o >= floor]
        clauses.append(f"severity IN ({','.join('?' for _ in allowed)})")
        params += allowed
    event_classes = dest.get("event_classes")
    if event_classes:
        classes = event_classes.split(",")
        clauses.append(f"event_class IN ({','.join('?' for _ in classes)})")
        params += classes
    where = " AND ".join(clauses) if clauses else "1=1"
    sql = (
        f"SELECT * FROM siem_events WHERE {where} "
        f"ORDER BY insert_seq ASC LIMIT ?"
    )
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(r) for r in rows]


def _record_attempt(
    conn: sqlite3.Connection,
    destination_id: str,
    *,
    now: datetime,
    success: bool,
    last_exported_event_id: "str | None" = None,
    last_error: "str | None" = None,
) -> None:
    now_iso = _utc_now_iso(now)
    if success:
        conn.execute(
            "UPDATE siem_export_state SET last_exported_event_id = ?, "
            "last_attempt_at = ?, last_success_at = ?, consecutive_failures = 0 "
            "WHERE destination_id = ?",
            (last_exported_event_id, now_iso, now_iso, destination_id),
        )
        conn.execute(
            "UPDATE siem_export_destinations SET last_used_at = ?, last_error = NULL "
            "WHERE destination_id = ?",
            (now_iso, destination_id),
        )
    else:
        conn.execute(
            "UPDATE siem_export_state SET last_attempt_at = ?, "
            "consecutive_failures = consecutive_failures + 1 "
            "WHERE destination_id = ?",
            (now_iso, destination_id),
        )
        conn.execute(
            "UPDATE siem_export_destinations SET last_error = ? WHERE destination_id = ?",
            (last_error, destination_id),
        )
    conn.commit()


def deliver_pending(
    conn: sqlite3.Connection,
    destination_id: str,
    *,
    install_id: str,
    sender: "Callable[..., None] | None" = None,
    clock: "Callable[[], datetime] | None" = None,
    max_events: int = 100,
    session_id: "str | None" = None,
    correlation_id: "str | None" = None,
) -> DeliveryReport:
    """One delivery pass for `destination_id`: at most `max_events` rows,
    cursor advanced one row at a time, only on confirmed delivery. See
    module docstring "DELIVERY" and "EXPORT-GAP HONESTY" for the full
    contract. Never raises for a sender failure, an unknown/disabled
    destination, or a not-yet-elapsed backoff window -- all three are
    typed `DeliveryReport` outcomes, not exceptions.
    """
    sender_fn = sender or default_sender
    clock_fn = clock or _default_clock

    dest = get_destination(conn, destination_id)
    if dest is None:
        return DeliveryReport(
            ok=False, destination_id=destination_id, attempted=0, delivered=0,
            gap_detected=False, last_error=None, refusal_reason="destination not found",
        )
    if not dest["enabled"]:
        return DeliveryReport(
            ok=False, destination_id=destination_id, attempted=0, delivered=0,
            gap_detected=False, last_error=None, refusal_reason="destination is disabled",
        )

    state = _get_export_state(conn, destination_id)
    now = clock_fn()

    if state["consecutive_failures"] > 0 and state["last_attempt_at"]:
        due_at = (
            _parse_utc_iso(state["last_attempt_at"]).timestamp()
            + _mirror.compute_backoff_seconds(state["consecutive_failures"])
        )
        if now.timestamp() < due_at:
            return DeliveryReport(
                ok=True, destination_id=destination_id, attempted=0, delivered=0,
                gap_detected=False, last_error=dest.get("last_error"),
                refusal_reason="backoff window not yet elapsed",
            )

    gap_detected = False
    cursor_anchor = None
    cursor_event_id = state["last_exported_event_id"]
    if cursor_event_id is not None:
        cursor_anchor = _audit.get_event(conn, cursor_event_id)
        if cursor_anchor is None:
            gap_detected = True
            _audit.record_event(
                conn,
                event_class="system",
                type=EXPORT_GAP_TYPE,
                severity="error",
                source_component="siem_pipeline",
                install_id=install_id,
                outcome="allowed",
                override_reason=_build_gap_reason(destination_id, cursor_event_id),
                session_id=session_id,
                correlation_id=correlation_id,
            )
            cursor_anchor = None  # resume from the earliest surviving row

    rows = _fetch_events_after(conn, cursor_anchor, dest, limit=max_events)

    delivered = 0
    for row in rows:
        try:
            payload = _siem_serialize.serialize_event(row, dest["type"])
            sender_fn(dest["endpoint"], payload, tls_verify=bool(dest["tls_verify"]))
        except Exception as exc:  # fail-soft boundary -- never raises past here
            last_error = f"delivery failed ({type(exc).__name__})"
            _record_attempt(conn, destination_id, now=now, success=False, last_error=last_error)
            return DeliveryReport(
                ok=False, destination_id=destination_id, attempted=delivered + 1,
                delivered=delivered, gap_detected=gap_detected, last_error=last_error,
                refusal_reason=None,
            )
        delivered += 1
        _record_attempt(
            conn, destination_id, now=now, success=True,
            last_exported_event_id=row["event_id"],
        )

    return DeliveryReport(
        ok=True, destination_id=destination_id, attempted=delivered, delivered=delivered,
        gap_detected=gap_detected, last_error=None, refusal_reason=None,
    )
