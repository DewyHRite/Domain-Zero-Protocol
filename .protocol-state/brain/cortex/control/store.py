"""control.db schema, migrations, and connection helper.

v9.13.0 UI-05 (+ UI-71 folded into this same migration, per
`SEC-SIEM-9.13.0-002` -- the `security_audit` -> `siem_events` rename lands
BEFORE any table by that literal name is ever created, so this module never
creates a `security_audit` table at any point in its history).

v9.13.0 UI-63 (schema v2, additive migration): adds `notification_events` and
`notification_read_state` -- the notification-addendum rev 2 ledger/
read-state tables (`docs/superpowers/specs/
2026-08-09-cortex-ui-design-nobara-addendum-notifications.md` A§3.3/A§4.2).
CRUD lives in the sibling `cortex/control/notifications.py`, matching the
"UI-08 owns the worker; this task owns only the shape" division of labour
`mirror_outbox`'s own DDL comment already established for this module. An
EXISTING v1 `control.db` migrates forward to v2 on its next `connect()` call
-- both new tables are created, `schema_meta.schema_version` advances to
"2", and every v1 row is left untouched (`_migrate_v2_add_notifications`
issues no `DROP`/`ALTER` against any v1 table); see
`tests/brain/test_cortex_control_store.py::
TestMigrationRoundTrip::test_v1_database_migrates_forward_to_v2_notification_tables`
for the direct proof.

v9.13.0 schema v4 (additive migration, P3 wave P3-I dispatch group I-B,
task T3.27a -- `theme_package_persistence` design doc §3.1/§5): adds
`theme_installations.package_content_hash` (a content-addressed pointer
into the SIBLING brain.db `theme_packages` table -- see
`cortex/theme_content.py`) and `theme_installations.content_state`
(`'ready'` | `'unavailable'`, Python-enforced closed set, no SQL `CHECK` --
same house-style rationale `siem_events`/`notification_events` already
established for a column whose valid-value set may need to grow). Every
PRE-EXISTING row (installed before this migration, when no persisted
content ever existed for any install) is backfilled to `content_state =
'unavailable'` -- an honest label for a state that already existed
silently, per that design doc's own §5 framing; NOT a demotion of anything
that used to work. No `theme_content_outbox` table is added (Megumi's
threat-model ruling 10.1: hard-fail, not outbox-retry, for
`install_theme()`'s cross-database write -- see `cortex/control/
themes.py`'s own module docstring for the full reasoning).

SEC-CORTEXUI-9.13.0-039 (task AMD10-30 item b, closes the gap this
paragraph used to leave open): `package_content_hash` is also how
`cortex/control/themes.py::remove_theme()` now finds and garbage-collects
an orphaned SIBLING brain.db `theme_packages` row on uninstall (when no
OTHER `theme_installations` row still references the same hash) -- see
that function's own docstring and `_gc_orphaned_package_content()` for the
opportunistic, deliberately-not-cross-database-atomic mechanism. This
schema (the column itself) is unchanged by that fix; only the CRUD layer
that reads it gained a new, optional capability.

v9.13.0 schema v3 (additive migration, `BUG-SIEMEXPORT-9.13.0-SIEMCURSOR-001`
-- DESIGN-001, 2026-08-12 Toji audit, HIGH): adds `siem_events.insert_seq`, a
durable, monotonic, NEVER-reused row-insertion-order counter. `siem_export.py`
now anchors its delivery cursor on this column instead of the caller-supplied
`occurred_at` event-time field, which the telemetry ingester deliberately
backfills with OLDER values as a normal startup condition (SIEM design §4.2
"BACKFILL-ON-STARTUP") -- a timestamp-only cursor predicate permanently
skipped any such backfilled row. See `_migrate_v3_add_siem_insert_seq()`'s own
docstring below for the full "why a persistent counter, not `MAX()`/`rowid`"
rationale and the cursor-migration-semantics proof for pre-existing
`siem_export_state` rows.

Governing spec: `docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
§7.1 (schema), §6.2 (credential-storage / brain.db separation), §7.2
(additive-key compatibility).
SIEM broadening: `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
§4 (local event store), §7 (export connectors).

`control.db` is the authoritative store for owner identity, the
`EffectiveUserProfile` precedence chain, and metadata-only local security
telemetry. It lives at `<cortex-data-root>/control/control.db` --
DELIBERATELY separate from `brain.db` (governing §6.2): "The verifier
database is separate from `brain.db`, allowing login and recovery guidance
when Cortex is encrypted, corrupt, missing, or being restored." Every
function in this module uses ONLY the existing platform-directory/private-
storage primitives already established for `brain.db` (`cortex/paths.py`'s
`data_dir()`, `cortex/recovery.py`'s `ensure_owner_only_dir()` /
`ensure_owner_only_new_file()`, and `cortex/crypto.py`'s
`_harden_windows_acl()` idiom those two recovery.py primitives already
delegate to) -- no new path-resolution or permission-hardening mechanism is
invented here (governing §22.4's corner-avoidance obligation).

RISK REGISTER ITEM 3 (2026-08-09 engineering plan §7): this module MUST NOT
import `store.py` (the `brain.db` engine), open a `brain.db` connection, or
depend on the vector/embedding stack in any way. Every function here must
succeed with `brain.db` missing, corrupt, or exclusively locked by another
process -- that property is what governing §6.2 depends on for login/recovery
guidance to work while Cortex itself is unusable, and it is tested directly
(`tests/brain/test_cortex_control_store.py`) rather than assumed from the
file separation alone.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable

from .. import paths as _paths
from .. import recovery as _recovery
from ..errors import ControlSchemaTooNewError

CONTROL_DB_FILENAME = "control.db"
CONTROL_SUBDIR = "control"

# The highest control.db schema this module understands. PRAGMA user_version
# is the single canonical authority (same convention store.py's own
# SUPPORTED_SCHEMA/PRAGMA user_version pair uses for brain.db -- see that
# module's header comment; not reinvented here). Bumping this constant, and
# adding a new entry to _MIGRATIONS below, is how a future change (e.g.
# UI-06's owner_identity columns, if they ever require a DDL change) declares
# itself. schema_meta's own 'schema_version' key is a diagnostic mirror only.
#
# v9.13.0 UI-63: bumped 1 -> 2 (additive: notification_events +
# notification_read_state, see module docstring above).
# v9.13.0 BUG-SIEMEXPORT-9.13.0-SIEMCURSOR-001: bumped 2 -> 3 (additive:
# siem_events.insert_seq, see module docstring above).
# v9.13.0 T3.27a (P3-I dispatch group I-B): bumped 3 -> 4 (additive:
# theme_installations.package_content_hash / .content_state, see module
# docstring above).
CONTROL_SCHEMA_VERSION = 4

# The exact table set governing §7.1 declares, plus the SIEM broadening
# (SIEM design §4.1 "broaden and rename... security_audit to siem_events" +
# §7.3's siem_export_destinations/siem_export_state) that UI-71 folds into
# this same migration. `theme_installations` is created but unused pending
# §9.6's I3b disposition (per this task's own scope note) -- its presence
# here is deliberate, not a stray table.
EXPECTED_TABLES = frozenset(
    {
        "schema_meta",
        "owner_identity",
        "profile_revisions",
        "effective_preferences",
        "disclosure_receipts",
        "theme_installations",
        "mirror_outbox",
        "siem_events",
        "siem_export_destinations",
        "siem_export_state",
        # v9.13.0 UI-63 (schema v2): notification-addendum ledger/read-state.
        "notification_events",
        "notification_read_state",
    }
)

# Field shapes governing §7.1 / SIEM design §3.2 bar from siem_events:
# "metadata-only local security events; never passwords, keys, retrieved
# content, prompts, or memory bodies." A future migration that adds any
# column named (or aliasing) one of these shapes to siem_events is a design
# violation, not a schema evolution -- test_siem_events_is_metadata_only in
# the sibling test module asserts the ACTUAL column set never intersects
# this banned set, so a future PR cannot silently reintroduce a body column.
SIEM_EVENTS_BANNED_COLUMNS = frozenset(
    {
        "body",
        "content",
        "message",
        "password",
        "key",
        "prompt",
        "memory_body",
        "raw_content",
        "text",
        "details",
    }
)

# v9.13.0 UI-63: the notification-addendum's own load-bearing security
# property (A§3.3, verbatim): "No body column exists in this schema. The
# absence is structural: there is no field a body could be written into, so
# a future careless change cannot quietly start storing one without a
# visible schema migration." Same discipline as SIEM_EVENTS_BANNED_COLUMNS
# above, extended with the addendum's own explicit list (A§7 acceptance
# criterion #2: "the build fails if a message/details/body/title/path/
# free-string field is ever added to any event type or table").
NOTIFICATION_EVENTS_BANNED_COLUMNS = frozenset(
    {
        "body",
        "content",
        "message",
        "details",
        "title",
        "path",
        "text",
        "raw_content",
        "description",
        "summary",
        "excerpt",
        "password",
        "key",
        "prompt",
        "memory_body",
    }
)


_DDL_V1: dict[str, str] = {
    # schema_meta: schema version and migration state (governing §7.1).
    # Key/value shape rather than a single-row table so future metadata
    # (e.g. the §7.2 "active allowlist version recorded in schema_meta")
    # is an additional row, never a column-adding migration.
    "schema_meta": """
        CREATE TABLE schema_meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """,
    # owner_identity: password verifier metadata and enrollment state
    # (governing §7.1, §6.2). Singleton row (CHECK id = 1) -- exactly one
    # owner per install, per governing §6's whole authentication model.
    # UI-06 owns the CRUD; this task owns only the shape.
    "owner_identity": """
        CREATE TABLE owner_identity (
            id                  INTEGER PRIMARY KEY CHECK (id = 1),
            enrollment_state    TEXT NOT NULL DEFAULT 'not_enrolled',
            verifier_hash       TEXT,
            verifier_salt       TEXT,
            verifier_algorithm  TEXT,
            verifier_version    INTEGER,
            verifier_params     TEXT,
            keyring_pepper_ref  TEXT,
            created_at          TEXT,
            updated_at          TEXT
        )
    """,
    # profile_revisions: immutable revision records with monotonic revision
    # number, scope, changed fields, actor, and UTC instant (governing §7.1).
    "profile_revisions": """
        CREATE TABLE profile_revisions (
            revision       INTEGER PRIMARY KEY,
            scope          TEXT NOT NULL,
            changed_fields TEXT NOT NULL,
            actor          TEXT NOT NULL,
            occurred_at    TEXT NOT NULL
        )
    """,
    # effective_preferences: current normalized value for each allowed
    # preference and scope (governing §7.1, §7.2's precedence chain).
    "effective_preferences": """
        CREATE TABLE effective_preferences (
            scope      TEXT NOT NULL,
            key        TEXT NOT NULL,
            value      TEXT,
            revision   INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (scope, key)
        )
    """,
    # disclosure_receipts: disclosure identifier, exact version/hash,
    # accepted/revoked state, local UTC instant, applicable pack identifier
    # (governing §7.1). Scaffolding only in v9.13.0 (UI-10) -- no persona
    # ships, so no row is ever written this release.
    "disclosure_receipts": """
        CREATE TABLE disclosure_receipts (
            disclosure_id  TEXT NOT NULL,
            version_hash   TEXT NOT NULL,
            state          TEXT NOT NULL,
            occurred_at    TEXT NOT NULL,
            pack_id        TEXT,
            PRIMARY KEY (disclosure_id, version_hash)
        )
    """,
    # theme_installations: manifest identity, source, creator, license,
    # content hash, validation result, activation state (governing §7.1).
    # Created but unused pending §9.6's I3b (multi-theme gallery) disposition
    # -- this task's own scope note; no writer exists in v9.13.0.
    "theme_installations": """
        CREATE TABLE theme_installations (
            manifest_id       TEXT PRIMARY KEY,
            source            TEXT,
            creator           TEXT,
            license           TEXT,
            content_hash      TEXT,
            validation_result TEXT,
            activation_state  TEXT,
            installed_at      TEXT
        )
    """,
    # mirror_outbox: pending Cortex mirror writes with revision and retry
    # state (governing §7.1, §7.3). UI-08 owns the worker; this task owns
    # only the shape.
    "mirror_outbox": """
        CREATE TABLE mirror_outbox (
            id              INTEGER PRIMARY KEY,
            revision        INTEGER NOT NULL,
            payload         TEXT NOT NULL,
            retry_count     INTEGER NOT NULL DEFAULT 0,
            last_attempt_at TEXT,
            status          TEXT NOT NULL DEFAULT 'pending',
            created_at      TEXT NOT NULL
        )
    """,
    # siem_events: the broadened/renamed table (SIEM design §3.2 common
    # envelope + §4). Metadata-only by construction -- see
    # SIEM_EVENTS_BANNED_COLUMNS above and its accompanying test. prev_hash
    # is the UI-80 hash-chain anchor column, created now (empty/unused until
    # UI-80) so that task is a pure logic addition, not a schema migration.
    #
    # SEC-SIEM-9.13.0-018 remediation (Megumi checkpoint UI-05-71, P1): this
    # table previously carried an unratified `extra_fields TEXT` catch-all
    # column with no citation in either governing spec. SIEM design §1.3
    # opens the envelope to EXACTLY four bounded-text field shapes
    # (`path_scope`, `override_reason`, `git_ref`, `error_detail_code`) and
    # states plainly: "Everything else... remains excluded... I am not
    # reopening that list" / "Adding a new field shape is a design change
    # requiring a fresh review, not a patch." Removed rather than
    # spec-ratified (Megumi's option (a), the minimal conformant fix) --
    # restorable later via a new _MIGRATIONS entry the moment a real,
    # spec-ratified need exists. The exact 17 columns below are the closed
    # envelope: the 14 common-envelope fields (§3.2) plus the three §1.3
    # bounded-text shapes not already in that table (`error_detail_code`
    # is already one of the 14).
    #
    # v9.13.0 schema v3 adds an 18th column, `insert_seq`, via
    # `_migrate_v3_add_siem_insert_seq()` below -- an INTERNAL,
    # never-caller-settable monotonic row-order counter, the same treatment
    # `prev_hash` already gets. It is NOT part of the 17-column closed
    # ENVELOPE (never caller-settable, never exported by `siem_serialize.py`
    # -- see that module's own explicit field-tuple discipline), so it does
    # not reopen the "exactly 17" ratification above.
    "siem_events": """
        CREATE TABLE siem_events (
            event_id           TEXT PRIMARY KEY,
            schema_version      INTEGER NOT NULL,
            occurred_at         TEXT NOT NULL,
            event_class         TEXT NOT NULL,
            type                TEXT NOT NULL,
            severity            TEXT NOT NULL,
            source_component    TEXT NOT NULL,
            install_id          TEXT NOT NULL,
            session_id          TEXT,
            correlation_id      TEXT,
            issue_id            TEXT,
            outcome             TEXT,
            error_detail_code   TEXT,
            path_scope          TEXT,
            override_reason     TEXT,
            git_ref             TEXT,
            prev_hash           TEXT
        )
    """,
    # siem_export_destinations (SIEM design §8.1): destination_id, type,
    # endpoint, credential_ref (opaque -- §7.4, never a literal secret),
    # tls_verify, min_severity, event_classes, enabled, created_at,
    # last_used_at, last_error.
    "siem_export_destinations": """
        CREATE TABLE siem_export_destinations (
            destination_id TEXT PRIMARY KEY,
            type           TEXT NOT NULL,
            endpoint       TEXT NOT NULL,
            credential_ref TEXT,
            tls_verify     INTEGER NOT NULL DEFAULT 1,
            min_severity   TEXT,
            event_classes  TEXT,
            enabled        INTEGER NOT NULL DEFAULT 0,
            created_at     TEXT NOT NULL,
            last_used_at   TEXT,
            last_error     TEXT
        )
    """,
    # siem_export_state (SIEM design §7.3): per-destination delivery cursor,
    # analogous in shape to mirror_outbox's retry-with-backoff pattern.
    "siem_export_state": """
        CREATE TABLE siem_export_state (
            destination_id          TEXT PRIMARY KEY,
            last_exported_event_id  TEXT,
            last_attempt_at         TEXT,
            last_success_at         TEXT,
            consecutive_failures    INTEGER NOT NULL DEFAULT 0
        )
    """,
}

# Table creation order matters only for FK-less schemas like this one in
# that it must be deterministic for the DDL to be readable/diffable; there
# are no foreign keys between these tables (each governing-§7.1 table is
# independently keyed), so any order is functionally safe.
_V1_TABLE_ORDER = (
    "schema_meta",
    "owner_identity",
    "profile_revisions",
    "effective_preferences",
    "disclosure_receipts",
    "theme_installations",
    "mirror_outbox",
    "siem_events",
    "siem_export_destinations",
    "siem_export_state",
)


# v9.13.0 UI-63 (schema v2): notification_events / notification_read_state
# (addendum A§3.3/A§4.2). notification_events is a SINGLE wide envelope
# table shared by every event `type` (the same "one table, all type-specific
# fields nullable" shape `siem_events` already uses above) -- 6 common
# envelope columns (`event_id`, `type`, `severity`, `occurred_at`, `source`,
# `correlation_id`) plus the 14 type-specific enum/identifier/bounded-int
# columns the addendum's A§4.2 type catalogue names across its 13 event
# types (`job_id`, `job_kind`, `outcome`, `item_count`, `error_code`,
# `agent`, `record`, `issue_id`, `status_tag`, `session_id`, `threshold`,
# `state`, `profile_revision`, `staleness_band`). `notifications.py` owns
# the closed per-type field-set enforcement (which columns a given `type`
# may actually populate) and every enum's membership set -- this module
# owns only the shape, exactly as `mirror_outbox`'s own comment establishes
# for that division of labour. NO free-string column exists anywhere in
# either table -- see NOTIFICATION_EVENTS_BANNED_COLUMNS above and its
# accompanying store/notifications tests.
_DDL_V2: dict[str, str] = {
    "notification_events": """
        CREATE TABLE notification_events (
            event_id          TEXT PRIMARY KEY,
            type              TEXT NOT NULL,
            severity          TEXT NOT NULL,
            occurred_at       TEXT NOT NULL,
            source            TEXT NOT NULL,
            correlation_id    TEXT,
            job_id            TEXT,
            job_kind          TEXT,
            outcome           TEXT,
            item_count        INTEGER,
            error_code        TEXT,
            agent             TEXT,
            record            TEXT,
            issue_id          TEXT,
            status_tag        TEXT,
            session_id        TEXT,
            threshold         TEXT,
            state             TEXT,
            profile_revision  INTEGER,
            staleness_band    TEXT
        )
    """,
    # notification_read_state: exactly the three columns addendum A§3.3
    # declares -- "event_id, read_at_utc, dismissed." The single-row
    # `notifications_seen_through` high-water mark (also A§3.3) is
    # DELIBERATELY NOT a column here or a third table -- it is stored as a
    # row in the ALREADY-EXISTING `schema_meta` key/value table (see that
    # table's own DDL comment above: "Key/value shape... so future metadata
    # is an additional row, never a column-adding migration" --
    # `preference_allowlist_version` is the existing precedent for exactly
    # this kind of control.db singleton scalar). This keeps the table COUNT
    # this task adds at exactly two, matching the plan row's own "the two
    # control.db tables" framing, while reusing established infrastructure
    # rather than inventing a bespoke singleton-row pattern a second time.
    "notification_read_state": """
        CREATE TABLE notification_read_state (
            event_id     TEXT PRIMARY KEY,
            read_at_utc  TEXT,
            dismissed    INTEGER NOT NULL DEFAULT 0
        )
    """,
}

_V2_TABLE_ORDER = ("notification_events", "notification_read_state")


def _migrate_v2_add_notifications(conn: sqlite3.Connection) -> None:
    """Additive-only: creates the two new tables and an index; touches no
    existing v1 table, row, or column. An existing v1 install's
    `owner_identity`/`profile_revisions`/`effective_preferences`/etc. data
    is untouched by this migration -- see this module's own header
    docstring for the direct migration-forward test reference."""
    for name in _V2_TABLE_ORDER:
        conn.execute(_DDL_V2[name])
    # Supports both the C-M6.2 evict-on-insert eviction query (ORDER BY
    # occurred_at) and the A§3.2 newest-first row list -- not required for
    # correctness (SQLite scans fine without it at this table's bounded
    # 200-row cap), added because the eviction query runs on every single
    # write.
    conn.execute(
        "CREATE INDEX idx_notification_events_occurred_at "
        "ON notification_events(occurred_at)"
    )
    _set_schema_meta(conn, "schema_version", "2")


def _migrate_v3_add_siem_insert_seq(conn: sqlite3.Connection) -> None:
    """`BUG-SIEMEXPORT-9.13.0-SIEMCURSOR-001` (DESIGN-001, 2026-08-12 Toji
    audit, HIGH) remediation: adds `siem_events.insert_seq`, a durable,
    monotonic, NEVER-reused row-insertion-order counter, and switches every
    export-cursor comparison (`siem_export.py`) onto it instead of the
    caller-supplied `occurred_at` event-time field -- see `audit.py`'s own
    `record_event()`/`_next_insert_seq()` comments for why `occurred_at`
    alone can never be a safe cursor (the telemetry ingester deliberately
    backfills OLDER `occurred_at` values as a NORMAL condition, SIEM design
    §4.2's "BACKFILL-ON-STARTUP").

    WHY A SEPARATE PERSISTENT `schema_meta` COUNTER, NOT `MAX(insert_seq) + 1`
    OR SQLITE'S OWN BARE `rowid`: both of those derive the next value from
    the CURRENTLY SURVIVING rows only. `siem_purge.py` (UI-88)'s
    `purge_all()` can delete EVERY row in `siem_events` in one operation
    (proven live by `tests/brain/test_siem_export.py::
    TestExportGapHonesty::test_gap_via_authorized_purge_also_detected`); a
    `MAX()`-of-remaining-rows (or bare `rowid`, which SQLite computes the
    exact same way absent `AUTOINCREMENT` on an INTEGER PRIMARY KEY --
    `siem_events`'s own primary key is the TEXT `event_id`, not an integer
    one) would then restart from 1 after such a purge, so a later row could
    receive a NUMERICALLY LOWER `insert_seq` than an already-surviving older
    row's own -- reintroducing the exact class of cursor-ordering defect
    this migration exists to close, just triggered by purge instead of
    backfill. A separate, persistent `schema_meta` counter row
    (`siem_events_insert_seq`), read + incremented + written by
    `audit._next_insert_seq()` INSIDE the SAME `BEGIN IMMEDIATE` transaction
    as the `siem_events` INSERT it accompanies, never resets regardless of
    how many rows are ever deleted.

    CURSOR MIGRATION SEMANTICS (disclosed, per this task's own dispatch:
    "define cursor migration semantics for existing destination cursor rows
    ... existing cursors must not cause re-delivery storms or skips"): every
    PRE-EXISTING `siem_events` row is back-filled with an `insert_seq` value
    assigned in ascending `(occurred_at, event_id)` order -- the EXACT SAME
    total order `siem_export._fetch_events_after()`'s OLD predicate already
    used. Any `siem_export_state.last_exported_event_id` cursor row that
    already existed before this migration therefore keeps EXACTLY the same
    meaning after it: "already delivered every row whose old
    (occurred_at, event_id) ordinal is <= the anchor row's own" becomes,
    provably, "already delivered every row whose insert_seq is <= the
    anchor row's own insert_seq" -- the identical partition of the table,
    because the assignment order is identical to the comparison order the
    old cursor already relied on. Zero re-delivery, zero skip, for any
    pre-existing cursor -- see `tests/brain/test_cortex_control_store.py::
    TestMigrationRoundTrip::
    test_v2_database_migrates_forward_to_v3_insert_seq_preserves_cursor_order`
    for the direct proof. Every row inserted AFTER this migration gets its
    `insert_seq` from the (now-seeded) persistent counter above, which
    continues seamlessly from the highest back-filled value -- no gap, no
    collision.
    """
    conn.execute("ALTER TABLE siem_events ADD COLUMN insert_seq INTEGER")
    rows = conn.execute(
        "SELECT event_id FROM siem_events ORDER BY occurred_at ASC, event_id ASC"
    ).fetchall()
    seq = 0
    for (event_id,) in rows:
        seq += 1
        conn.execute(
            "UPDATE siem_events SET insert_seq = ? WHERE event_id = ?",
            (seq, event_id),
        )
    conn.execute(
        "CREATE UNIQUE INDEX idx_siem_events_insert_seq ON siem_events(insert_seq)"
    )
    _set_schema_meta(conn, "siem_events_insert_seq", str(seq))
    _set_schema_meta(conn, "schema_version", "3")


def _migrate_v4_add_theme_content_pointer(conn: sqlite3.Connection) -> None:
    """v9.13.0 T3.27a (P3-I dispatch group I-B): additive-only. Adds
    `package_content_hash`/`content_state` to `theme_installations`
    (design doc §3.1/§5) and backfills every PRE-EXISTING row (the only
    rows that could possibly have `package_content_hash IS NULL`
    immediately after the `ALTER TABLE` below, since no new install can
    occur until `init_schema()` returns) to `content_state = 'unavailable'`
    -- no race window, no existing column/row/value touched or removed.

    SEC-CORTEXUI-9.13.0-042 remediation (Megumi, 2026-08-19 P3-I review,
    CWE-1188): the column's schema-level DEFAULT is the pessimistic
    'unavailable' state, not the affirmative 'ready' state. This has zero
    live callers depending on the old 'ready' default -- `install_theme()`
    always writes `content_state` explicitly, and this migration's own
    backfill `UPDATE` below already sets pre-existing rows to
    'unavailable' regardless of the column default -- so the fix is a
    same-migration correction (this schema version has not shipped to any
    real install) rather than a new schema bump. Corrected here rather than
    left at the affirmative default because a raw INSERT that forgets to
    name the column (a future migration, a debugging script, a direct SQL
    write bypassing `install_theme()`) must degrade to "cannot render" by
    default, never silently claim a theme is ready when nothing wrote its
    content."""
    conn.execute("ALTER TABLE theme_installations ADD COLUMN package_content_hash TEXT")
    conn.execute(
        "ALTER TABLE theme_installations ADD COLUMN content_state TEXT NOT NULL DEFAULT 'unavailable'"
    )
    conn.execute(
        "UPDATE theme_installations SET content_state = 'unavailable' "
        "WHERE package_content_hash IS NULL"
    )
    _set_schema_meta(conn, "schema_version", "4")


def _set_schema_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _create_v1_schema(conn: sqlite3.Connection) -> None:
    for name in _V1_TABLE_ORDER:
        conn.execute(_DDL_V1[name])
    _set_schema_meta(conn, "schema_version", "1")
    # governing §7.2's "additive-key compatibility" rule: "the active
    # allowlist version is recorded in control.db's schema_meta." Recorded
    # from v1 onward so UI-07/UI-41/UI-68's later allowlist additions have
    # a place to bump without a schema migration of their own.
    _set_schema_meta(conn, "preference_allowlist_version", "1")


# Ordered migration steps: version N -> the function that migrates a DB
# currently at version (N-1) (or fresh, version 0) up to version N. A future
# schema change is a single new entry here, not a rewrite of this framework
# -- the same "single chokepoint" discipline store.py's init_schema()
# dispatch uses for brain.db, scaled down for a schema with (so far) exactly
# one version.
_MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: _create_v1_schema,
    2: _migrate_v2_add_notifications,
    3: _migrate_v3_add_siem_insert_seq,
    4: _migrate_v4_add_theme_content_pointer,
}


def _current_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def init_schema(conn: sqlite3.Connection) -> None:
    """Bring `conn`'s database up to CONTROL_SCHEMA_VERSION, idempotently.

    Fails closed (ControlSchemaTooNewError) if the DB's PRAGMA user_version
    is already higher than any migration this module registers -- an older
    engine must never guess at a newer control-store schema's shape (same
    posture store.py's _assert_schema_compatible uses for brain.db).
    """
    current = _current_version(conn)
    target = max(_MIGRATIONS) if _MIGRATIONS else 0
    if current > target:
        raise ControlSchemaTooNewError(
            f"control.db schema v{current} is newer than this engine's control-store "
            f"module supports (v{target}). Upgrade this install before using control.db."
        )
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = current
        for step in sorted(_MIGRATIONS):
            if step <= version:
                continue
            _MIGRATIONS[step](conn)
            version = step
        if version != current:
            conn.execute(f"PRAGMA user_version = {version}")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def control_dir(
    repo_root: str | Path, config: dict | None = None, *, allow_unsafe: bool = False
) -> Path:
    """`<cortex-data-root>/control/`, created owner-only if absent.

    Reuses `paths.data_dir()` (the SAME external, platform-directory-resolved
    Cortex data root `brain.db` uses) plus `recovery.ensure_owner_only_dir()`
    (the SAME POSIX-0700/Windows-ACL-hardened directory primitive already
    established for `memories_dir()`/`model_cache()` -- see that function's
    own docstring for the full permission-hardening contract). No new
    path-resolution or permission mechanism is introduced here.
    """
    d = _paths.data_dir(repo_root, config, allow_unsafe=allow_unsafe) / CONTROL_SUBDIR
    # ISS-INSTALLLOCKLATE-9.13.0-001: created only under an install root that still exists (a purge between
    # data_dir() and here must not leave a bare, unmarked directory); see paths.ensure_install_child_dir.
    _paths.ensure_install_child_dir(d)
    return d


def control_db_path(
    repo_root: str | Path, config: dict | None = None, *, allow_unsafe: bool = False
) -> Path:
    """`<cortex-data-root>/control/control.db`, pre-created owner-only (0600 /
    Windows-ACL-hardened) if absent, via `ensure_owner_only_new_file()` --
    the same primitive already established for owner-only file creation
    (`recovery.ensure_owner_only_new_file`), used here for the first time
    against a real database file. brain.db's own file-level hardening
    remains deferred to Wave B4 per that primitive's own CALLER CONTRACT
    note (`store.py`'s `Store.__init__` deliberately does NOT call it for
    `db_path`, to preserve `SEC-ACCESS-008`'s fail-open branch and
    `orphans.py`'s pre-existence-dependent classifiers) -- this module has
    no equivalent absence-dependent invariant to protect, so the primitive
    is safely reused here regardless of brain.db's own deferred status.
    """
    path = control_dir(repo_root, config, allow_unsafe=allow_unsafe) / CONTROL_DB_FILENAME
    _recovery.ensure_owner_only_new_file(path)
    return path


class ControlConnection(sqlite3.Connection):
    """`sqlite3.Connection` that remembers WHICH install it was opened for.

    AMD10-105 (`ISS-ENROLLAFTERDELETE-9.13.0-001`): `owner_identity.enroll()`
    receives only a connection, yet deciding whether a `control.db` with no
    owner row is a genuine first run or a wiped one needs the install's
    identity (`repo_root` + `config`) to find its install-ledger record. Rather
    than change every caller of `enroll()` (the service's `AuthService`, the
    facade, tests), `connect()` -- the single canonical opener (MUST-10) --
    attaches `ledger_ctx = (repo_root, config)` here. A connection built any
    other way (an in-memory unit-test database, a raw `sqlite3.connect`) has no
    such attribute and `enroll()` applies no ledger opinion to it, exactly as
    before. The attribute is identity metadata only: no secret, no path."""

    ledger_ctx: "tuple[str | Path, dict | None] | None" = None


def connect(
    repo_root: str | Path, config: dict | None = None, *, allow_unsafe: bool = False
) -> sqlite3.Connection:
    """Open (creating if absent) `control.db`, with schema applied.

    RISK REGISTER ITEM 3: this function never imports `store.py`, never
    opens a `brain.db` connection, and has no dependency on the vector/
    embedding stack -- see this module's own header docstring. Every call
    resolves and creates ONLY paths under `<cortex-data-root>/control/`.
    """
    path = control_db_path(repo_root, config, allow_unsafe=allow_unsafe)
    conn = sqlite3.connect(str(path), timeout=10.0, factory=ControlConnection)
    conn.ledger_ctx = (repo_root, config)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    init_schema(conn)
    return conn
