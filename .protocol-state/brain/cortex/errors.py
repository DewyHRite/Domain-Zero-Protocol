"""Shared Cortex exceptions and exit codes."""


class CortexError(Exception):
    """Base class for expected Cortex failures."""

    exit_code = 1


class DependencyError(CortexError):
    """Required vector or embedding dependency is unavailable."""

    exit_code = 3


class UnsafePathError(CortexError):
    """A configured path escapes the accepted safety boundary."""

    exit_code = 4


class MigrationKeyMismatchError(CortexError):
    """BUG-MIGRATEV7ENC-9.13.0-001: a schema-migration/rollback function in
    `store.py` (`migrate_v4_to_v5`/`migrate_v5_to_v6`/`migrate_v6_to_v7`/
    `rollback_v5`/`rollback_v6`/`rollback_v7`, via `_open_migration_connection`)
    opened a connection to `db_path` but could not read it: either no
    `encryption_key` was passed for a SQLCipher-encrypted-at-rest brain.db, or
    the wrong 32-byte key was passed. Without this guard the caller would see
    only a raw, undocumented `sqlite3.DatabaseError: file is not a database` --
    a driver-level artifact of SQLCipher's page-1 HMAC check failing, which says
    nothing about WHICH of the two conditions occurred or what to do about it.

    Distinct from `CortexKeyUnavailableError` (exit_code 8): that error is
    raised by `crypto.resolve_key()` when no key SOURCE is available at all (no
    env var, no keystore entry, no interactive TTY). This error is raised only
    after a connection was already opened with SOME key value (or none) and
    that key was proven wrong by an actual failed read against `db_path` --
    a different failure mode at a different call site, so it gets its own
    exit code rather than overloading an unrelated one."""

    exit_code = 54


class PytestDataDirIsolationError(CortexError):
    """A6.1 (`ISS-KEYRINGFLOOD-9.13.0-001`, v9.13.0): `data_dir()`/
    `resolve_install_segment()` was called while a pytest run is active
    (`"pytest" in sys.modules`) with no explicit isolation -- neither
    `DZP_CORTEX_DATA_DIR` nor `DZP_CORTEX_INSTALL_GROUP` set in the
    environment, nor an explicit `config["data_dir"]`/`config["install_group"]`
    passed by the caller. Deliberately a DIFFERENT exception class from
    `UnsafePathError` (Megumi plan-review ruling (a)): `UnsafePathError` is a
    location-SAFETY guard with a legitimate `allow_unsafe=True` escape hatch
    for real operators; this is a test-HYGIENE guard, and conflating the two
    would let a legitimate `allow_unsafe=True` override silently defeat this
    guard too. Measured root cause this guard closes: 5,353 directories /
    41.4 GB accumulated under `<os-data-root>/dzp-cortex/<sha256(repo)>` from
    unmocked `tmp_path`-repo test runs, each producing a distinct,
    never-reclaimed hash segment. The `tests/conftest.py` autouse fixture
    (A6.1b) pins `DZP_CORTEX_DATA_DIR` for every in-suite test BEFORE this
    guard could ever fire in practice -- this exception exists purely as
    defense-in-depth for a caller that reaches `data_dir()`/
    `resolve_install_segment()` without going through that fixture (e.g. a
    module-level/collection-time call, per Megumi's own disclosed caveat that
    `PYTEST_CURRENT_TEST` is unset at collection time -- addressed here by
    signalling on `"pytest" in sys.modules` instead)."""

    exit_code = 53


class QueryUnavailable(CortexError):
    """Query cannot run because the store is missing or empty."""

    exit_code = 2


class SchemaTooNewError(CortexError):
    """The Cortex DB schema (PRAGMA user_version) is newer than this engine
    supports. v9.3.4 preflight (PLAN-DESIGN-001 §0): an old engine must fail
    closed rather than write v1 rows into a migrated (v2) shared DB."""

    exit_code = 5


class SchemaMismatchError(CortexError):
    """The canonical schema marker (PRAGMA user_version) and its metadata mirror
    (metadata.schema_version) disagree. Indicates a partially migrated or
    repaired DB; the engine fails closed instead of guessing (IMPL-001)."""

    exit_code = 6


class GraphSchemaError(CortexError):
    """Graph tables are absent or at incompatible schema — requires v9.6.0+ engine.
    Raised when a caller attempts a graph operation on a v2 (pre-migration) DB,
    or when required graph tables are missing from the schema. (WI-5, v9.6.0)"""

    exit_code = 7


class CortexKeyUnavailableError(CortexError):
    """The encryption key could not be resolved (no env key, no keystore entry,
    and no interactive TTY for a passphrase prompt). v9.8.0 PLAN-CORTEX-ENC-001
    (SEC-CORTEX-ACCESS-007b): non-interactive lifecycle events must surface this
    as exit code 8 and fail-soft when the step is not required."""

    exit_code = 8


class ControlSchemaTooNewError(CortexError):
    """The control.db schema (PRAGMA user_version) is newer than this engine's
    control-store module supports. v9.13.0 UI-05 (governing spec §7.1): the
    same fail-closed posture store.py already uses for brain.db (see
    SchemaTooNewError above), applied to the separate control.db authoritative
    profile/owner-identity/telemetry store -- an old engine must never guess
    at a newer control-store schema's shape."""

    exit_code = 10


class OwnerIdentityError(CortexError):
    """Base class for owner-identity (Argon2id password verifier) failures.
    v9.13.0 UI-06 (governing spec §6.2): `cortex/control/owner_identity.py`'s
    CRUD/enrollment-state-machine errors all derive from this. Acts as a
    fallback exit code for callers that catch the family generically; each
    subclass below overrides with its own more specific code."""

    exit_code = 11


class OwnerAlreadyEnrolledError(OwnerIdentityError):
    """`enroll()` was called while an owner is already enrolled. Re-enrollment
    is `reenroll()`'s job, gated on an explicit `authorized=True` from a
    caller that has already completed governing §6.3's four-gate flow."""

    exit_code = 12


class OwnerPreviouslyEnrolledError(OwnerIdentityError):
    """`enroll()` was called on a `control.db` that holds no owner row, but the
    install ledger records that an owner WAS enrolled for this install (or a
    ledger file exists that cannot be read, so "never enrolled" cannot be
    proven). AMD10-105 (`ISS-ENROLLAFTERDELETE-9.13.0-001`): a deleted or wiped
    `control.db` must not turn the install back into a first-run one that anyone
    can enroll into. Recovery is the explicit, USER-run terminal ceremony
    (`python dzp.py cortex-ui --reset-owner-password`), never a silent
    re-enrollment.

    Deliberately its OWN class (not `OwnerAlreadyEnrolledError`): no owner is
    enrolled RIGHT NOW, and a caller that wants to tell "an owner exists" from
    "an owner existed and the record is gone" must be able to."""

    exit_code = 61


class OwnerNotEnrolledError(OwnerIdentityError):
    """`verify()`/`change_password()` was called before any `enroll()`."""

    exit_code = 13


class OwnerVerifierCorruptError(OwnerIdentityError):
    """The stored `owner_identity` verifier row is missing a required field,
    uses an unsupported algorithm/version, or fails to decode -- fails closed
    rather than being silently treated as "verification failed" (which would
    misleadingly blame the password instead of the record)."""

    exit_code = 14


class OwnerReenrollNotAuthorizedError(OwnerIdentityError):
    """`reenroll()` was called without `authorized=True`. A password alone
    does not authorize re-enrollment -- that requires the governing §6.3
    four-gate break-glass flow, enforced by a later service layer
    (UI-18/UI-19/UI-35/UI-36), not by this CRUD module itself."""

    exit_code = 15


class OwnerKeyringPepperUnavailableError(OwnerIdentityError):
    """A verifier row was enrolled with a keyring pepper, but the OS keyring
    is unavailable or the pepper entry is missing at verification time.
    Raised instead of silently verifying without the pepper (governing §6.2's
    "never silently weaker without a surfaced state")."""

    exit_code = 16


class OwnerVerificationFailedError(OwnerIdentityError):
    """`change_password()`'s current-password check failed. Distinct from a
    bare `False` return of `verify()` because a password-change caller needs
    an exception it can let propagate, not a boolean it must remember to
    check."""

    exit_code = 17


class ProfileError(CortexError):
    """Base class for `EffectiveUserProfile` precedence-resolver failures.
    v9.13.0 UI-07 (governing spec §7.2 preference model + §11.3 update flow):
    `cortex/control/profile.py`'s resolver/writer errors all derive from
    this. Acts as a fallback exit code for callers that catch the family
    generically; each subclass below overrides with its own more specific
    code."""

    exit_code = 18


class ProfileValidationError(ProfileError):
    """A preference write (or a non-persistent preview value) failed
    validation: unknown allowlist key, wrong type/shape, non-finite number,
    out-of-bounds value, or an oversized string/JSON payload. Maps to the
    governing spec §11.2 stable error taxonomy's `validation_failed` code at
    the future API layer -- this module raises the Python exception; the
    string-code mapping is that layer's job, not this one's."""

    exit_code = 19


class ProfileRevisionConflictError(ProfileError):
    """A preference write's `expected_revision` no longer matches
    `control.db`'s current `profile_revisions` revision at commit time.
    Governing spec §11.3: "Concurrent stale updates return `revision_conflict`
    with the latest normalized profile. There is no last-write-wins behavior
    across unknown revisions." Carries `latest_profile`
    (`EffectiveUserProfile`) and `current_revision` (int) so a caller can
    inspect what changed and retry against the fresh revision -- this is a
    signal to retry, not a dead end."""

    exit_code = 20

    def __init__(self, latest_profile, current_revision: int):
        super().__init__(
            f"expected_revision is stale; control.db is now at revision "
            f"{current_revision}"
        )
        self.latest_profile = latest_profile
        self.current_revision = current_revision


class ProfileUnknownScopeError(ProfileError):
    """`update_preference()` was called with a `scope` argument other than
    `profile.SCOPE_OWNER_GLOBAL` or `profile.SCOPE_PROJECT_OVERRIDE_PREFIX`
    (governing §7.2's precedence chain has exactly two persisted, writable
    tiers -- `safe_defaults` is a code-level floor and `preview` is
    non-persistent by definition, so neither is a valid write target)."""

    exit_code = 21


class DisclosureError(CortexError):
    """Base class for disclosure-receipt failures. v9.13.0 UI-10 (governing
    spec §7.1: `disclosure_receipts`): `cortex/control/disclosure.py`'s
    write-path scaffolding errors all derive from this. Acts as a fallback
    exit code for callers that catch the family generically; its one
    subclass below overrides with its own more specific code. Exit codes
    22-24 are reserved for the concurrently-developed UI-08 (`mirror.py`);
    this task's range starts at 25 per dispatch."""

    exit_code = 25


class DisclosureValidationError(DisclosureError):
    """`record_receipt()` was called with a malformed `disclosure_id`,
    `version_hash`, `state`, `pack_id`, or `occurred_at` -- unknown state
    value, oversized/malformed identifier, or wrong type. Fails closed
    rather than silently coercing or truncating the offending field."""

    exit_code = 26


class AuditError(CortexError):
    """Base class for `siem_events` write-path failures. v9.13.0 UI-10
    (governing spec §7.1 `siem_events`; SIEM design
    `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
    §3-4): `cortex/control/audit.py`'s `record_event()` errors all derive
    from this. Acts as a fallback exit code for callers that catch the
    family generically; its one subclass below overrides with its own more
    specific code."""

    exit_code = 27


class AuditValidationError(AuditError):
    """`record_event()` was called with a field outside its closed-envelope
    contract: an unknown `event_class`/`type`/`severity`/`source_component`/
    `outcome`/`error_detail_code` enum value, an oversized or malformed
    bounded-text field (`path_scope`/`override_reason`/`git_ref`), or a
    malformed opaque identifier (`event_id`/`install_id`/`session_id`/
    `correlation_id`). Fails closed -- SIEM design §3.2: "If a value cannot
    be expressed as one of these shapes, it is not eligible to be in an
    event." Distinct from the structural `TypeError` a caller gets for
    passing an undeclared field entirely (e.g. `password=`); this error
    covers a DECLARED field with an INVALID value."""

    exit_code = 28


class PlaintextExportRefusedError(CortexError):
    """A plaintext export (`brain export --snapshot`) was requested from a brain
    with encryption.enabled=true, without the explicit --plaintext-ok consent
    flag. C2-4 (v9.9.1, RISK-ENC-006 remainder): the Toji cortex-snapshot.md
    export path predates encryption-at-rest and reads memories JSONL directly
    (bypassing the encrypted brain.db entirely), so it is a plaintext-disclosure
    surface that must be consent-gated rather than silently written. USER
    decision (2026-07-05): keep the export plaintext (not encrypt-by-default);
    require explicit opt-in instead."""

    exit_code = 9


class MirrorError(CortexError):
    """Base class for `cortex/control/mirror.py`'s outbox-worker failures.
    v9.13.0 UI-08 (governing spec §7.3: the Cortex mirror). Acts as a
    fallback exit code for callers that catch the family generically; each
    subclass below overrides with its own more specific code. Follows the
    same family pattern `ProfileError` (exit_code 18) established for
    `cortex/control/profile.py`."""

    exit_code = 22


class MirrorCortexUnavailableError(MirrorError):
    """`brain.db` could not be written by the mirror's `cortex_writer` seam
    right now -- missing dependency, schema too new, locked/corrupt file,
    an encrypted file with no plain-sqlite3 access, or any other
    `CortexError`/`sqlite3.Error`/`OSError`. Governing §7.3: "the preference
    update still succeeds in `control.db`, the UI displays 'Cortex mirror
    pending,' and the outbox retries with bounded backoff when Cortex
    recovers." This exception is the single signal `project_profile()`/
    `drain_outbox()` treat as "leave the outbox row pending and retry
    later" -- callers never need to enumerate the underlying cause."""

    exit_code = 23


class MirrorPayloadRejectedError(MirrorError):
    """`build_mirror_payload()` refused to project a preference key because
    it matches a banned credential-shaped name pattern (governing §7.3: "It
    does not include credential or token material."). Defensive: today's
    `profile.PREFERENCE_ALLOWLIST` cannot produce such a key, so this should
    be unreachable in production; it exists so a future allowlist addition
    cannot silently start mirroring a credential-shaped field to Cortex."""

    exit_code = 24


class LegacyMigrationError(CortexError):
    """Base class for `cortex/control/migrate_legacy_macos.py` failures.
    v9.13.0 UI-11 (governing spec §18.2: legacy macOS data migration --
    dry-run, backup, conflict detection, atomic cutover, rollback flow from
    the legacy `~/.local/share/dzp-cortex` default to the platform-directory-
    resolved location). Acts as a fallback exit code for callers that catch
    the family generically. Exit codes 29-31 belong to the concurrently
    developed UI-09 (`bootstrap.py`); this task's range starts at 32 per
    dispatch. Only 32-33 are minted today (33 is the sole condition this
    module's public functions raise internally and catch within the same
    call); 34-35 remain reserved for a future service/CLI layer over this
    module that may want distinct exit codes for conditions this module
    currently reports as typed `ok=False` results instead of exceptions
    (e.g. conflict-abort, rollback failure) -- see that module's docstring
    for why its PUBLIC functions never raise for an expected failure mode."""

    exit_code = 32


class LegacyMigrationVerificationError(LegacyMigrationError):
    """Raised INTERNALLY by `migrate_legacy_macos.py`'s atomic-move helper
    when a staged copy (the cross-volume `copy-verify-swap` fallback path)
    or a completed move does not match the source manifest it was verified
    against. Never crosses a public function's boundary as an exception --
    `execute_cutover()` catches this within the same call and converts it
    into a typed `CutoverResult(ok=False, ...)`, attempting a rollback to
    the pre-cutover backup when one exists. Exists as a real exception
    class (rather than an inline `raise ValueError`) so the internal
    verify-then-abort control flow reads the same way the rest of this
    error family does, and so a future caller that wants to `except` this
    specific condition directly can."""

    exit_code = 33


class BootstrapError(CortexError):
    """Base class for `cortex/control/bootstrap.py`'s agent-bootstrap
    profile-projection-adapter failures. v9.13.0 UI-09 (governing spec §7.4:
    "Every Claude and Codex session bootstrap must call the profile
    projection adapter..."). Acts as a fallback exit code for callers that
    catch the family generically; its one subclass below overrides with its
    own more specific code. Deliberately NOT raised for an ordinary refresh
    failure (a transient control.db problem) -- §7.4 requires THAT case to
    degrade gracefully (retain the previous profile), never to raise. This
    family exists only for genuine caller-contract violations, which must
    fail closed rather than being silently absorbed into the degrade path."""

    exit_code = 29


class BootstrapInvalidPreviousProfileError(BootstrapError):
    """`bootstrap_profile(..., previous=...)` was called with a `previous`
    that is not an `EffectiveUserProfile` (and not `None`). Fails closed
    rather than silently treating a malformed previous-state object as "no
    previous profile" -- that would incorrectly route through the initial-
    bootstrap path and skip the degraded-retention behavior §7.4 requires
    for a live-session refresh, masking exactly the caller bug this
    validation exists to catch."""

    exit_code = 30


class TelemetryIngestError(CortexError):
    """`cortex/control/telemetry_ingest.py`'s (v9.13.0 UI-79) Tier-1
    staging-file ingester failures. Exit codes 34-35 were reserved for this
    task's own dispatch (36-37 reserved separately for the concurrently
    developed UI-77 `host_integrity` emission work); this family claims 34
    and explicitly leaves 35 UNUSED for now, mirroring the exact
    disclosed-reservation convention `LegacyMigrationError`'s own docstring
    already established for 34-35 before this task claimed 34 of the two.

    Raised INTERNALLY ONLY -- e.g. when the configured staging path exists
    but is a directory rather than a file (a caller/configuration error,
    not a data-quality problem `ingest()`'s per-line handling already
    covers). `ingest()` catches this within the same call and converts it
    into a typed `IngestResult(error=...)`, the same "never crosses a
    public function's boundary as an exception" convention
    `LegacyMigrationVerificationError` already establishes in this same
    package -- `ingest()`'s public contract is to always return a result,
    never raise, so a background/service-side caller can never be crashed
    by a single bad pass."""

    exit_code = 34


class SiemSerializeError(CortexError):
    """Base class for `cortex/control/siem_serialize.py` failures. v9.13.0
    UI-82 (SIEM design `docs/superpowers/specs/
    2026-08-10-siem-integration-design-megumi.md` §7.1-7.2): the JSON
    Lines/CEF/syslog serializers' errors all derive from this. Acts as a
    fallback exit code for callers that catch the family generically; its
    one subclass below overrides with its own more specific code. Follows
    the same family-with-one-validation-subclass pattern already
    established by `AuditError`/`AuditValidationError`,
    `DisclosureError`/`DisclosureValidationError` in this same package.

    Exit codes 35 (reserved, unused, `TelemetryIngestError`'s own family)
    and 36-37 (reserved for the concurrently-developed UI-77
    `host_integrity` emission work, not yet built) are deliberately
    skipped -- this family claims the next two genuinely free codes, 40-41,
    per this task's dispatch (the concurrently-developed UI-80 hash-chain
    work claims 38-39, the two lowest free codes ahead of this family)."""

    exit_code = 40


class SiemSerializeValidationError(SiemSerializeError):
    """A `row` argument passed to `to_json_lines()`/`to_cef()`/
    `to_syslog()`/`serialize_event()` is missing a required field (one of
    the `siem_events` NOT NULL columns), or `severity` is not one of
    `SEVERITY_MAP`'s four declared values (so no numeric CEF/syslog
    severity can be looked up, `SEC-SIEM-9.13.0-014`), or
    `serialize_event()` was called with a `format_name` outside
    `SUPPORTED_FORMATS`. Fails closed rather than emitting a
    partially-formed or silently-defaulted wire message."""

    exit_code = 41


class HashChainError(CortexError):
    """Base class for `cortex/control/audit_chain.py`'s (v9.13.0 UI-80)
    `siem_events` hash-chain (`prev_hash`) failures -- canonical
    serialization, genesis-anchor resolution, and chain-reset-marker
    write-path errors. Exit codes 35-37 remain reserved exactly as
    `TelemetryIngestError`'s own docstring already discloses (35: that
    task's own unused reservation; 36-37: the concurrently developed UI-77
    `host_integrity` emission work) -- this family claims the next two FREE
    codes, 38-39, per this task's own dispatch coordination note. Acts as a
    fallback exit code for callers that catch the family generically; its
    one subclass below overrides with its own more specific code."""

    exit_code = 38


class UnknownCanonicalSchemaVersionError(HashChainError):
    """`canonical_serialize()`/`next_prev_hash()`/`genesis_hash()` were
    asked to canonicalize or anchor a `siem_events` row (or a new row about
    to be written) whose `schema_version` has no registered canonical
    serializer/genesis anchor in `audit_chain.py`'s
    `_CANONICAL_SERIALIZERS`/`_GENESIS_ANCHOR_BY_VERSION` maps. Fails closed
    rather than guessing at a serialization algorithm this engine does not
    yet understand for that schema version (the same posture
    `SchemaTooNewError` already establishes for `brain.db` and
    `ControlSchemaTooNewError` for `control.db` itself).

    Unreachable via any real v9.13.0 call path today: `audit.SCHEMA_VERSION`
    is a fixed internal constant (always `1`) that `record_event()` writes
    unconditionally, and `audit_chain.py`'s two version maps are kept in
    lockstep with it by construction -- see
    `tests/brain/test_siem_hash_chain.py::
    TestCanonicalSerialization::test_serializer_registry_is_in_lockstep_with_audit_schema_version`.
    This exists as a fail-closed guard for a FUTURE `SCHEMA_VERSION` bump
    that forgets to add a matching serializer/anchor entry in the same
    change -- exercised directly only by unit tests constructing a
    synthetic, unregistered `schema_version` value."""

    exit_code = 39


class SiemPurgeError(CortexError):
    """Base class for `cortex/control/siem_purge.py` (v9.13.0 UI-88) `siem_events`
    ledger-purge failures. Sukuna condition C7's capability-class half
    (`audits/2026-08-10-sukuna-siem-export-amendment-review.md` AR-07/AR-08;
    governing spec §8.1/§24, §10 Telemetry row: "purge the local ledger" is
    `break_glass`). Acts as a fallback exit code for callers that catch the
    family generically; its one subclass below overrides with its own more
    specific code.

    Deliberately NOT raised for a missing/malformed confirmation token --
    that is the documented "expected failure" path (dispatch: "Never raises
    for expected failures"), returned as a typed `PurgeResult(ok=False,
    refusal_reason=...)` instead, the same "never crosses a public
    function's boundary as an exception" convention `LegacyMigrationError`/
    `TelemetryIngestError` already establish in this package. This family
    exists for genuine caller-contract violations (a malformed `before`
    argument shape) that must fail closed rather than being silently
    absorbed into the refusal path, which exists specifically for the
    four-gate authorization question, not for argument-shape bugs.

    Exit codes 42-43 are the next two free codes after `SiemSerializeError`/
    `SiemSerializeValidationError` (40-41), per this task's dispatch
    coordination note (UI-80/UI-82's own families claim 38-41)."""

    exit_code = 42


class SiemPurgeInvalidRequestError(SiemPurgeError):
    """`purge_before()` was called with a `before` argument that is not a
    non-empty string shaped like an RFC 3339 UTC instant
    (`YYYY-MM-DDTHH:MM:SSZ`, matching `audit.py`'s own `occurred_at` format
    -- see `siem_purge._validate_before()`). Distinct from the confirmation-
    token refusal path: a malformed `before` is a caller-contract violation
    (structural, like `AuditValidationError`), not the four-gate
    authorization question the confirmation token answers."""

    exit_code = 43


class SiemExportError(CortexError):
    """Base class for `cortex/control/siem_export.py` (v9.13.0 UI-83) export-
    connector failures: destination CRUD, credential storage/resolution, and
    delivery-worker infrastructure failures. Fallback exit code for callers
    that catch the family generically; its one subclass below overrides with
    its own more specific code.

    Deliberately NOT raised for a missing/malformed step-up confirmation
    token (governing spec Sec8.1/Sec24, SEC-SIEM-9.13.0-017 ruling) -- that
    is the documented "expected failure" refusal path (the same
    `PurgeResult(ok=False, refusal_reason=...)`-shaped convention
    `SiemPurgeError` establishes for UI-88), returned as a typed
    `DestinationMutationResult(ok=False, refusal_reason=...)` instead. This
    family exists for genuine caller-contract violations (malformed
    destination fields, an unknown `destination_id`) that must fail closed,
    not for the authorization question the step-up token answers. Also NOT
    raised by the delivery worker's own fail-soft contract (SIEM design
    Sec5.4, extended to export delivery per governing Sec8.1): a destination
    that is down, times out, or fails TLS negotiation is reported via
    `DeliveryReport(ok=False, last_error=...)`, never an exception -- "an
    export failure never affects local operation."

    Exit codes 44-45 are the next two free codes after `SiemPurgeError`/
    `SiemPurgeInvalidRequestError` (42-43)."""

    exit_code = 44


class SiemExportValidationError(SiemExportError):
    """A caller-contract violation in `cortex/control/siem_export.py`: a
    malformed destination field (unknown `type`, unparseable `endpoint`,
    `min_severity`/`event_classes` outside the closed enums), or an unknown
    `destination_id` passed to a mutation/delivery function. Distinct from
    the step-up-refusal path: this is a structural/shape violation (like
    `AuditValidationError`/`SiemPurgeInvalidRequestError`), not the
    authorization question the step-up confirmation token answers."""

    exit_code = 45


class NotificationError(CortexError):
    """Base class for `cortex/control/notifications.py` failures. v9.13.0
    UI-63 (notification-addendum rev 2 `docs/superpowers/specs/
    2026-08-09-cortex-ui-design-nobara-addendum-notifications.md` A§3.3/
    A§4.2: `notification_events`/`notification_read_state` envelope +
    taxonomy + ledger/read-state CRUD). Acts as a fallback exit code for
    callers that catch the family generically; its one subclass below
    overrides with its own more specific code. Follows the same
    family-with-one-validation-subclass pattern already established by
    `AuditError`/`AuditValidationError`, `SiemPurgeError`/
    `SiemPurgeInvalidRequestError` in this same package.

    Exit codes 46-47 are the next two free codes after `SiemExportError`/
    `SiemExportValidationError` (44-45)."""

    exit_code = 46


class ThemeError(CortexError):
    """Base class for `cortex/control/themes.py` failures (v9.13.0 dzp-train
    `train_20260817T210601Z_cortex-ui-full-ship`, task T3.27: `theme_
    installations`-backed gallery + `themes.py` full wiring). Governing spec
    §7.1 (`theme_installations`: manifest identity, source, creator, license,
    content hash, validation result, activation state) and §12 (Level-1
    visual theme manifest/sandbox rules). Acts as a fallback exit code for
    callers that catch the family generically; each subclass below overrides
    with its own more specific code. Follows the same
    family-with-several-validation-subclasses pattern already established by
    `ProfileError`'s own four subclasses in this same package.

    Exit codes 48-52 are the next five free codes after `NotificationError`/
    `NotificationValidationError` (46-47)."""

    exit_code = 48


class ThemeValidationError(ThemeError):
    """A theme manifest failed ingestion-time validation: missing/malformed
    required field, an unsupported `risk_level` (v9.13.0 ships Level-1
    `"visual"` themes only -- Level-2 persona packs are fully designed but
    explicitly excluded from this release per
    `docs/superpowers/specs/2026-08-09-cortex-ui-design-nobara.md` §4.6),
    an oversized manifest/asset-name payload, a reserved token name
    (accent-ramp/on-accent/focus-ring/glow -- reserved against the Level-1
    accent-hue derivation system, governing §7.2's `accent_hue` bullet), a
    remote-origin reference in any field (governing §8's CSP has no remote
    sources; §12.2 prohibits remote URLs/network fonts/tracking pixels
    outright), or a path-traversal/absolute asset path. Maps to the
    governing spec §11.2 stable error taxonomy's `theme_rejected` code at
    the API layer -- this module raises the Python exception; the
    string-code mapping is that layer's job, not this one's."""

    exit_code = 49


class ThemeNotFoundError(ThemeError):
    """A theme operation (`inspect_manifest`/`preview`/`activate`/
    `deactivate`/`remove`) referenced a `manifest_id` with no matching
    `theme_installations` row."""

    exit_code = 50


class ThemeAlreadyInstalledError(ThemeError):
    """`install_theme()` was called with a manifest `id` that already has a
    `theme_installations` row (the table's `manifest_id` primary key already
    exists) -- a caller must remove or reinstall under a different id rather
    than silently overwrite an existing installation's provenance."""

    exit_code = 51


class ThemeInUseError(ThemeError):
    """`remove_theme()` was called against the currently ACTIVE theme.
    Removing an active theme's row would leave the `active_theme` preference
    pointing at a manifest_id with no backing installation -- the caller
    must deactivate (or `revert_to_professional`) first."""

    exit_code = 52


class ContentGenerationRaceError(CortexError):
    """ISS-BACKUPFRESHRACE-9.13.0-001 T2 (v9.13.0, A18-4, Megumi's plan-review
    M-cond 9): raised by `Store.forget_source()` when its own
    `expected_content_generation` re-check -- performed INSIDE the same
    `BEGIN IMMEDIATE` transaction the delete itself runs in, immediately
    after the lock is acquired and before any `DELETE` -- finds the LIVE
    `content_generation` no longer matches the value the caller's
    just-taken (or just-confirmed-current) inline backup reflects. The same
    transaction also rejects a changed restore epoch at an equal generation.

    This is the structural closure of Variant B's residual TOCTOU window
    (Todo's design record §3.1, Megumi's review §1.1): a concurrent writer
    (a second Forget request, a separate `brain index` OS process) landed
    between the inline backup and this transaction's lock acquisition.
    The transaction is rolled back (no partial delete, no tombstone write)
    and this error propagates to the caller -- `cortex_ui.service.api.
    forget._forget()`'s bounded retry loop catches it, takes a FRESH
    inline backup (which necessarily reflects the new live generation),
    and retries; exhausting the bound fails closed
    (`ErrorCode.CORTEX_DEGRADED`) rather than looping forever under
    sustained contention or silently deleting against a backup that no
    longer describes the live state.

    Deliberately its OWN `CortexError` subclass rather than a bare
    `RuntimeError`/`ValueError`: `map_cortex_exception_to_error_code()`'s
    existing generic `CortexError` catch-all already maps any UNCAUGHT
    instance to `CORTEX_DEGRADED` (matching every other schema/consistency-
    class Cortex failure), so a caller that does NOT specifically retry
    (e.g. a future direct `Store.forget_source()` caller outside the route
    layer) still fails closed with a recognizable, non-generic error
    rather than an unmapped `INTERNAL_FAILURE`."""

    exit_code = 55


class AmbientServiceConfigError(CortexError):
    """ISS-TESTLIVECONTROLWRITE-9.13.0-001 (AMD10-57 step 2, v9.13.0): raised
    EAGERLY, at `cortex_ui.service.app.create_app()` construction time (never
    lazily, never only on first route/request), when NONE of the following
    hold: (1) the caller-supplied `config` already carries a truthy
    `config['data_dir']`/`config['install_group']` (a genuinely, explicitly
    configured install -- `config=None` counts as "no", not "unknown"),
    checked via `cortex.paths.config_has_isolation_signal(config)` --
    deliberately config-ONLY, never also honoring an env-var signal outside
    pytest (a non-pytest script with `DZP_CORTEX_DATA_DIR` merely present
    but never consumed must still be rejected here); (2) pytest is active
    (`"pytest" in sys.modules`) AND an isolation signal (env OR config) is
    present -- `cortex.paths.has_isolation_signal(config)`, the SAME
    predicate `cortex.paths._guard_pytest_unisolated()` already evaluates
    for `data_dir()`/`resolve_install_segment()`. Both branch (1)'s
    config-only check and branch (2)'s env-or-config check share a single
    implementation of the config-key half (`config_has_isolation_signal()`,
    which `has_isolation_signal()` itself calls internally) -- so the
    config-key check itself can never independently drift between the two
    branches, even though branch (1) deliberately omits the env-var check
    branch (2) performs; or (3) the caller explicitly passed
    `ambient_default_intent=True` to `create_app()` --
    granted to exactly ONE call site,
    `cortex_ui.launcher._build_default_server()`, the shipped launcher's own
    real, user-consented first-run path.

    Deliberately its OWN exception class, parallel to
    `PytestDataDirIsolationError` (never that class itself): this guard is
    NOT scoped to "pytest is running" -- it fires for a standalone,
    non-pytest script exactly as readily as for an unisolated in-suite test,
    which is the precise incident this closes (a standalone debug script,
    never running under the pytest runner, whose `create_app()` call reached
    the live, ambient `%LOCALAPPDATA%\\dzp-cortex\\<repo-hash>\\control\\
    control.db` and wrote two real rows to it -- see the root-cause record,
    `.protocol-state/pending-appends/2026-09-19-yuuji-TESTLIVECONTROLWRITE-
    rootcause.md`, Step 4's sandboxed reproduction). Checked ONCE, centrally,
    before ANY of `create_app()`'s ~20 default connection/resource factories
    are constructed -- this closes the identical hole for the brain.db-family
    seams (retrieval/graph/memory/indexing/freshness/theme_brain) as a
    byproduct of the central placement, not merely the control.db-family
    seams this incident's own reproduction hit.

    Does NOT change `create_app()`'s pre-existing "never touches the DB"
    laziness contract -- this check does no I/O at all, it only inspects the
    `config` dict/env/keyword-argument shape already in hand. Only
    `create_app()`'s OTHER pre-existing claim, "never validates anything
    about where control.db would be", stops being true; see that function's
    own updated docstring."""

    exit_code = 56


class NotificationValidationError(NotificationError):
    """A caller-contract violation in `cortex/control/notifications.py`:
    an unknown `type`/`severity`/`source` enum value, a type-specific field
    supplied for a `type` that does not declare it in A§4.2's per-type
    field set (e.g. `job_id=` on an `agent.entry_filed` event), a
    malformed opaque identifier, an out-of-bounds bounded integer, a
    malformed `occurred_at`, an unknown `event_id` passed to a read-state
    mutation, or a malformed `mark_all_read(through=...)` instant. Fails
    closed -- addendum A§4.2's governing rule: "If a value cannot be
    expressed as [an enum member, a UTC instant, an opaque identifier, a
    grammar-bound identifier, or a bounded integer] -- it is not eligible
    to be in an event." Distinct from the structural `TypeError` a caller
    gets for passing an undeclared field entirely (e.g. `message=`,
    `body=`, `details=`, `title=`, `path=` -- none of these are parameters
    `record_event()` accepts at all, matching `audit.record_event()`'s own
    closed keyword-only-signature discipline); this error covers a
    DECLARED field with an INVALID value or an event carrying a field its
    own `type` does not permit."""

    exit_code = 47


class PytestMirrorDirIsolationError(CortexError):
    """AMD10-55 batch 2 remediation round 1 (`ISS-LIVEDATADIRDELETE-9.13.0-001`
    G3): `cortex.paths.backup_mirror_root()` was called while a pytest run is
    active (`"pytest" in sys.modules`) with no explicit mirror isolation --
    neither `DZP_CORTEX_MIRROR_DIR` set in the environment nor an explicit
    `config["backup"]["mirror_dir"]` passed by the caller.

    Deliberately CHECKS A DIFFERENT SIGNAL than `PytestDataDirIsolationError`'s
    own `has_isolation_signal()` (`DZP_CORTEX_DATA_DIR`/`DZP_CORTEX_INSTALL_GROUP`):
    that signal is UNCONDITIONALLY present under pytest (the `tests/conftest.py`
    `_dzp_cortex_ephemeral_data_dir` autouse fixture pins `DZP_CORTEX_DATA_DIR`
    for every test), so reusing it here would make this guard a permanent
    no-op -- exactly the gap that let a real leak reach the live per-user
    `dzp-cortex-backups/` root (measured: 6 real backup files + manifests
    written by `tests/brain/test_ui01g_extraction.py`'s restore test on
    2026-09-23, discovered by Gojo's session monitoring). This guard requires
    a signal that specifically indicates the MIRROR (not merely the data
    dir) was isolated. The `tests/conftest.py` `_dzp_cortex_ephemeral_mirror_dir`
    autouse fixture (added in this same remediation) pins `DZP_CORTEX_MIRROR_DIR`
    for every in-suite test, so this guard fires in practice only as
    defense-in-depth for a caller that reaches `backup_mirror_root()` without
    going through that fixture -- identical posture to
    `PytestDataDirIsolationError`'s own."""

    exit_code = 58


class PytestPrimaryLedgerIsolationError(CortexError):
    """AMD10-55 batch 2 remediation round 2 (`ISS-LIVEDATADIRDELETE-9.13.0-001`,
    finding `ISS-LEDGERVANISHFRESH-9.13.0-001`): `cortex.paths._primary_ledger_root()`
    was called while a pytest run is active (`"pytest" in sys.modules`) with no
    explicit primary-ledger isolation -- `DZP_CORTEX_PRIMARY_LEDGER_DIR` not set
    in the environment.

    Mirrors `PytestMirrorDirIsolationError`'s own reasoning exactly, one level
    up the same family: `cortex.paths.per_user_cortex_root()` (the primary
    per-user install ledger's root) is a FIXED, unconfigurable path -- unlike
    `data_dir()`'s override-aware resolution, it always resolves to the real
    `<os-data-root>/dzp-cortex`, by design, for every OTHER caller (e.g.
    `backup_mirror_root()`'s own containment check, `recover.py`'s G2 delete
    boundary). Neither the pre-existing `DZP_CORTEX_DATA_DIR` fixture nor the
    round-1 `DZP_CORTEX_MIRROR_DIR` fixture touches this path at all, so
    without a THIRD, dedicated isolation signal, every pytest call through
    `cortex.paths.data_dir()`'s default branch read AND wrote the real,
    per-user `installs.json` -- measured 2026-09-23: `ledgerfresh-a`,
    `ledgerfresh-b`, `ledgerfresh-sticky`, `ledgerfresh-vanish` segments
    (created by this very remediation's own RED test run, before this guard
    existed) landed in the live `%LOCALAPPDATA%\\dzp-cortex\\installs.json`,
    the same class of leak `PytestMirrorDirIsolationError`'s own docstring
    already describes for the mirror ledger. Fix: ensure this call goes
    through the `tests/conftest.py` autouse fixture that pins
    `DZP_CORTEX_PRIMARY_LEDGER_DIR` to a `tmp_path_factory` root, or pass an
    explicit override for a test that intentionally exercises the real
    per-user ledger location."""

    exit_code = 59


class PytestDefaultRootUnisolatedError(CortexError):
    """AMD10-55 batch 2 remediation round 4 (`ISS-LIVEDATADIRDELETE-9.13.0-001`,
    finding `ISS-TESTLIVEROOTDIR-9.13.0-001`): `cortex.paths.resolve_data_dir()`
    (and therefore `data_dir()`, which calls it first) computed a DEFAULT-branch
    (no explicit `config['data_dir']` override) directory that resolves inside
    the REAL, live per-user Cortex root while a pytest run is active, and
    `cortex.paths._os_data_root()` -- or the `LOCALAPPDATA`/`XDG_DATA_HOME`
    environment variable it reads -- was never actually redirected away from
    its true, process-start value.

    Deliberately a DIFFERENT signal from every other guard in this family:
    `PytestDataDirIsolationError`/`_guard_pytest_unisolated()` only checks
    whether the caller supplied ANY isolation hint (`config['install_group']`
    counts) -- it says nothing about whether the ROOT those hints are applied
    under is itself safe. That gap is exactly what let `config['install_group']`
    alone satisfy `_guard_pytest_unisolated()` while `resolve_data_dir()`'s
    default branch still computed `_os_data_root() / "dzp-cortex" / <segment>`
    against the real, unmocked OS data root -- measured 2026-09-23: Gojo found
    `ledgerfresh-a`, `ledgerfresh-b`, `ledgerfresh-sticky` re-created directly
    under the live `%LOCALAPPDATA%\\dzp-cortex\\` root by
    `tests/brain/test_paths_ledger_fresh_install.py` (this remediation's own
    round-2 regression file) even though every one of its tests set
    `config['install_group']` and therefore never tripped
    `PytestDataDirIsolationError` at all.

    This guard compares the CURRENT resolved default-branch directory against
    a value cached from `cortex.paths._os_data_root()` at module import time
    (before any test's `monkeypatch` could have run) -- so a test that
    redirects `_os_data_root()` itself (`monkeypatch.setattr`) or its
    underlying `LOCALAPPDATA`/`XDG_DATA_HOME` env var (`monkeypatch.setenv`)
    is correctly recognised as isolated and never trips this guard, while a
    test that supplies ONLY a segment-selecting hint (`install_group`) with
    the root itself untouched is correctly caught. Fix: redirect
    `cortex.paths._os_data_root()` (or `LOCALAPPDATA`/`XDG_DATA_HOME`) to a
    `tmp_path` root for the test, matching the established
    `isolated_os_root` fixture pattern in `tests/brain/
    test_paths_vanished_tripwire.py`."""

    exit_code = 60


class CortexDataDirVanishedError(CortexError):
    """AMD10-55 batch 2, G4 (`ISS-LIVEDATADIRDELETE-9.13.0-001`, spec
    Revision 3 R3-1/R3-2): raised by `cortex.paths._assert_not_vanished()`
    -- called from `paths.data_dir()` strictly BEFORE any directory-creation
    side effect -- when the per-user install ledger (or its off-directory
    mirror) records that this install previously held data, but the
    resolved data directory is now missing, or present without a
    `brain.db`. This is the closing half of gap 4 from the 2026-09-18
    incident this train row answers: a vanished data directory must never
    be silently indistinguishable from a genuine first run.

    It is also raised when the data directory is missing (or has no
    `brain.db`) and EITHER install ledger -- primary or mirror -- exists but
    is unreadable (corrupt, malformed, a directory or dangling link in the
    file's place, or a record that has lost its boolean `has_data`): the
    tripwire cannot prove the install never held data, so it fails closed
    exactly as owner enrollment does (AMD10-119,
    `SEC-ENROLLLEDGER-9.13.0-P3-007`, USER ruling 2026-09-30; hardened by
    AMD10-121). The unreadable file is never modified, and the message names it.
    A `brain.db` counts as present only when it plausibly is a database (a
    zero-byte or garbage file does not, while one that exists but cannot be
    read does), see `cortex.paths._has_brain_db`
    (`SEC-ENROLLLEDGER-9.13.0-P3-016`, `SEC-ENROLLLEDGER-9.13.0-P3-020`). The single-invocation break-glass
    `DZP_ALLOW_CORTEX_REINIT=1` bypasses those two causes (a surviving ledger record, or an unreadable
    ledger), loudly.

    It is raised a THIRD time when the per-user ledger ROOT itself cannot be resolved at all (on Windows no
    `LOCALAPPDATA`; elsewhere no `XDG_DATA_HOME` and no resolvable home directory) and the data directory is
    missing or has no `brain.db` (`cortex.paths._primary_ledger_root_or_refuse`,
    `SEC-ENROLLLEDGER-9.13.0-P3-029`). The root cannot be resolved, so there is no ledger evidence to
    bypass: `DZP_ALLOW_CORTEX_REINIT=1` does not bypass this one. The remedy is to make the per-user data
    location resolvable (`SEC-ENROLLLEDGER-9.13.0-P3-031`).

    Deliberately its OWN class (not `UnsafePathError`, matching the same
    reasoning `PytestDataDirIsolationError`'s own docstring gives for its
    class choice): a caller must be able to catch this specific condition
    to offer the two documented recovery paths (`brain recover
    --from-mirror`, or the single-invocation break-glass
    `DZP_ALLOW_CORTEX_REINIT=1`) without also catching every other
    unsafe-path rejection this package raises for unrelated reasons."""

    exit_code = 57


class DataDirRepoRootMissingError(UnsafePathError):
    """`ISS-STRAYLIVEINSTALL-9.13.0-001` (2026-10-20): raised by
    `cortex.paths.data_dir()` -- strictly BEFORE any directory, install-marker or
    install-ledger write -- when the DEFAULT resolution branch (no explicit
    `config['data_dir']` override) would CREATE a new install for a `repo_root`
    that is not an existing directory.

    The incident shape: a plain (non-pytest) script called `data_dir()` /
    `db_path()` / `memories_dir()` / `model_cache()` / `index_log()` with a
    throwaway or nonexistent repo path. The pytest-only isolation guards do not
    apply outside pytest, so a permanent LIVE install directory, its marker and
    two live ledger records were created for a path that never existed. Every
    legitimate caller passes a repo root that exists (the CLI's `--repo` defaults
    to the current directory, the Cortex UI launcher and e2e lane run with the
    repo as cwd).

    An install that ALREADY exists (its data directory is present) is never
    affected, so a repo that is later moved or deleted does not lock its owner
    out of the data. Use the non-creating `cortex.paths.resolve_data_dir()` for
    ad hoc inspection of where an install WOULD live.

    A subclass of `UnsafePathError` (a path-safety refusal) with its own exit
    code, so a caller can still tell this condition apart."""

    exit_code = 62


class PytestLeaseIsolationError(CortexError):
    """AMD10-147 Step 6 (`ISS-CAPACITYLEASE-9.13.0-001`, Megumi `PytestLeaseIsolation`): `cortex.paths.host_lease_root()`
    was called while a pytest run is active (`"pytest" in sys.modules`) with no lease isolation --
    `DZP_CORTEX_LEASE_DIR` not set in the environment.

    The host capacity lease root is a FIXED, per-user, machine-wide location (`<os-data-root>/dzp-cortex-host`),
    deliberately outside every install's data directory, so neither the data-dir, mirror nor primary-ledger fixtures
    touch it. Without a dedicated isolation signal, every test that admits an index run would take a REAL lease in
    the live root and could hold a developer's real bulk class for the length of the test. The `tests/conftest.py`
    autouse fixture `_dzp_cortex_ephemeral_lease_dir` pins `DZP_CORTEX_LEASE_DIR` to a `tmp_path_factory` root for
    every test, so this guard fires in practice only for a caller that reaches the resolver outside that fixture.

    A TEST-ENVIRONMENT defect, not an ordinary refusal: admission lets it PROPAGATE (it is never mapped to
    `LEASE_UNAVAILABLE`), so a missing fixture can never read as a refusal and let a test pass by accident."""

    exit_code = 63
