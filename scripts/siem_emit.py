#!/usr/bin/env python3
"""siem_emit -- Tier-1 dependency-free SIEM emission shim (v9.13.0 UI-72).

Governing documents:
  - `docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
    §7.1 (siem_events declaration), §11.2 (stable API error taxonomy).
  - `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
    §4.2 (Tier-1 repo-local staging-file architecture), §5.4 (the fail-soft
    contract, binding on every emission point), §3.2/§3.3 (common envelope +
    field-shape rules), §3.4 (type/source_component catalogue).

SCOPE (per this task's dispatch): this module is the EMISSION side only --
it appends one envelope-conformant JSON line per event to the Tier-1 staging
file. It never opens `control.db`, never imports `cortex.*`, and never talks
to the authoritative `siem_events` writer (`cortex/control/audit.py`, UI-10).
Bridging the staging file into `control.db` is UI-79's ingester, a separate
task. Wiring this shim into real hook/gate scripts (`precommit_guard`,
`idgov_gate`, `secret_scan`, `release_gate`, `protocol_validation`, ...) is
UI-73/74/77/78's scope -- this task proves the shim against 2-3 SIMULATED
call sites (see `tests/brain/test_siem_emit.py`), it does not modify any
real hook script.

WHY DEPENDENCY-FREE, CONCRETELY: a git pre-commit hook subprocess and a
release-gate script are Tier-1's whole reason for existing (SIEM design
§4.2) -- they must stay fast and must not risk failing (or even just slowing
down) a commit because Cortex's heavier import surface (embedding model,
vector-store bindings, etc.) is unavailable, misconfigured, or slow to
import. This module therefore imports ONLY the stdlib: `json`, `os`, `re`,
`uuid`, `hashlib`, `datetime`, `pathlib`. No `cortex.*` import of any kind,
directly or transitively.

===========================================================================
D1 -- ENUM MIRROR DISCLOSURE (D7-class pattern, same shape as UI-12's
`TestIdgovGrammarParity`)
===========================================================================
The authoritative closed enums/field-shape rules for a `siem_events` row
live in `cortex/control/audit.py` (UI-10) -- `EVENT_CLASSES`, `SEVERITIES`,
`OUTCOMES`, `TYPE_CATALOGUE`, `SOURCE_COMPONENTS`, `ERROR_DETAIL_CODES`, and
the `path_scope`/bounded-text/`issue_id` validation functions. This module
CANNOT import `audit.py` (that would pull in `cortex.errors` and, through
the package `__init__`, the rest of the Cortex import surface this shim
exists specifically to avoid). Every one of those enums and validators is
therefore MIRRORED here, verbatim in content, as a deliberate, disclosed
duplication -- not an independent design.

The drift risk this creates is the SAME class of risk UI-12 disclosed for
`audit.py`'s own local `_ISSUE_ID_RE` mirror of `scripts/idgov/grammar.py`,
and it is closed the SAME way: `tests/brain/test_siem_emit.py::
TestAuditParity` imports BOTH this module and `cortex.control.audit` and
asserts frozenset/behavioral equality on every mirrored surface. A future
edit to either module that breaks parity fails that test immediately,
instead of shipping a silent divergence between what the Tier-1 shim will
accept and what the Tier-2 authoritative writer will actually persist.

===========================================================================
D2 -- install_id MIRROR DISCLOSURE
===========================================================================
SIEM design §3.2 says `install_id` "reuses the existing stable Cortex
install identity (`cortex/paths.py::install_id`)". That function is a single
pure expression -- `sha256(str(Path(repo_root).resolve()).lower())[:12]` --
with zero Cortex-specific dependencies of its own. Reimplementing that exact
one-line algorithm here (`_local_install_id`) reuses the ALGORITHM without
importing the `cortex` package, giving every Tier-1 event the identical
`install_id` a Tier-2 direct-write event for the same repo would carry.
Parity-tested the same way as D1.

===========================================================================
D3 -- fail-soft implementation posture (SIEM design §5.4, binding)
===========================================================================
1. Catch-all exception boundary: `emit()` NEVER raises past its own call,
   under any failure (disk full, permission denied, corrupt staging file,
   validation failure, process killed mid-write, lock contention -- see D6
   below) -- this is the ENFORCED mechanism (a bare `except Exception`
   around the whole body, returning `False` on any failure).
2. `emit()` never acquires, creates, or waits on any lock OUTSIDE its own
   staging file -- in particular, never `.protocol-state/.state.lock`. The
   ONLY lock this module ever touches is the small, staging-file-scoped
   `_StagingLock` introduced by D6 below (a sibling `<staging file>.lock`
   marker file next to the staging file itself, touched by nothing else in
   this codebase).
3. Validation failure results in silent drop (`emit()` returns `False`),
   never an exception, never a retry loop.
4. DISCLOSED, not silently omitted: SIEM design §5.4 item 1 "recommends" a
   hard ≤50ms I/O timeout. This module does NOT implement an OS-level
   watchdog/timeout (a genuinely enforced hard timeout needs a
   platform-different mechanism -- a signal-based alarm on POSIX, a second
   thread + `Thread.join(timeout)` on Windows -- which is real complexity
   out of proportion to this M-sized proof-of-concept task). The bound this
   module actually delivers is ALGORITHMIC, not wall-clock-enforced: the
   staging file is capped at `MAX_EVENTS` (2,000) lines by FIFO eviction
   (§4.2), so the worst-case per-append cost (a full read+rewrite when
   eviction fires, see D5 below) is bounded by a small, fixed line count,
   not by an unbounded file. `tests/brain/test_siem_emit.py` includes a
   generous wall-clock smoke assertion (not a hard contract) confirming
   `emit()` stays fast in practice. Flagged here as a genuine, disclosed gap
   against the recommendation, for a future task to close if a real
   incident ever demonstrates it matters.

===========================================================================
D4 -- rotation policy (SIEM design §4.2: "FIFO evict-at-write at 2,000
events or 90 days, whichever is hit first")
===========================================================================
`_rotate_if_needed()` runs BEFORE every append: it reads the existing
staging file (if any), drops lines older than `MAX_AGE_DAYS` (parsed from
each line's own `occurred_at`; a line whose JSON can't be parsed or whose
`occurred_at` is missing/malformed is conservatively KEPT by age -- it is
never dropped just because eviction couldn't reason about it), then, if the
survivor count is still >= `MAX_EVENTS`, trims the oldest survivors to leave
exactly one slot for the event about to be appended. This is a full
read-and-rewrite on every call, which is acceptable ONLY because the file
is itself capped at ~2,000 short JSON lines by this same mechanism (a
few hundred KB at most) -- disclosed as the V1 approach; UI-79's ingester
is the durable, authoritative consumer, so this staging file's own
efficiency only needs to bound local disk growth, not be maximally fast.

===========================================================================
D5 -- local exception class
===========================================================================
`SiemEmitValidationError` is a LOCAL exception (subclasses `ValueError`),
distinct from `cortex.errors.AuditValidationError` (D1's dependency-free
constraint applies here too). It is used internally by `build_envelope()`
and is NEVER allowed past `emit()`'s own catch-all boundary (D3 item 1) --
callers of the public `emit()` function never see it. It is exposed at
module level only so `tests/brain/test_siem_emit.py` and
`tests/siem_emit_contract.py` can assert against `build_envelope()`
directly (the pre-fail-soft validation layer) as well as against `emit()`
(the fail-soft-wrapped public entrypoint).

===========================================================================
D6 -- CROSS-PROCESS STAGING LOCK (`BUG-SIEMEMIT-9.13.0-SIEMROTATE-001`,
SEC-001, 2026-08-12 Toji audit, HIGH) -- concurrent rotation was UNSAFE
===========================================================================
BEFORE this remediation, `_rotate_if_needed()` performed an UNLOCKED
read-modify-write (read the whole file, compute survivors, `write_text()`
the trimmed result) as a SEPARATE operation from `_append_line()`'s own
append. Multiple independent gate/hook PROCESSES calling `emit()`
concurrently against the SAME staging file could interleave these two
operations: a process holding a stale in-memory copy of the file could
rewrite it AFTER another process had already appended its own event,
silently erasing that event -- both calls would still report success. Toji's
own concrete interleaving (finding text, verbatim): "producer A reads the
old 2,000 lines; producer B reads the same lines, rewrites to 1,999, and
appends B; producer A then rewrites its stale 1,999-line view and appends A.
B is gone."

FIX CHOSEN (Toji's option (a) -- "one cross-process synchronization +
atomic replacement protocol covering rotation AND append"): `_rotate_
and_append()` below now performs rotation-eviction AND the new line's
append as ONE lock-guarded, atomically-written unit -- `_StagingLock`
covers the ENTIRE critical section, and the result is persisted via a
temp-file + `os.replace()` (never a partial/interleaved write, even across
a mid-write crash). Toji's alternative option (b) -- redesigning so
producers ONLY ever atomically append and a single separate owner performs
compaction -- was considered and NOT chosen: it would require inventing a
"single compactor" ownership protocol (who runs it, how often, how a
crashed compactor is detected) that this Tier-1 shim's existing "no
scheduler, no background process, dependency-free" design has no natural
home for; option (a) is the smaller, fully self-contained change that
closes the SAME race with no new moving parts.

`_StagingLock` is a MINIMAL, dependency-free, cross-process mutual-exclusion
lock scoped to ONE staging file (never a shared/global lock -- see D3 item 2
above), using the SAME `os.open(O_CREAT | O_EXCL)` exclusive-create idiom
`scripts/idgov/registry.py::Lock` already establishes elsewhere in this
repo (proven Windows-safe there: `O_EXCL` is honored by Python's `os.open`
on Windows via the underlying `CreateFileW`, no `msvcrt`/`fcntl` platform
branch needed). It is a deliberately SEPARATE, smaller class -- not a reuse
of `registry.Lock` -- because the two call sites have fundamentally
different fail-soft contracts: `registry.Lock` is allowed to block a
human-scale batch operation for up to its own `ttl` (default 120s) and
eventually raise `TimeoutError`; a git pre-commit hook or release gate
calling `siem_emit.emit()` must NEVER stall that long (this module's own
"WHY DEPENDENCY-FREE" section above: "they must stay fast and must not risk
failing... a commit"). `_StagingLock` therefore uses a small fixed wait
budget (`_LOCK_MAX_WAIT_S`, 0.5s) and, on exhausting it, raises
`_StagingLockTimeout` -- caught by `emit()`'s own existing D3-item-1
catch-all, so lock contention degrades to the SAME silent-drop-and-
return-`False` behavior every other internal failure already gets. This is
consistent with, not a new exception to, the fail-soft contract: a dropped
event under rare lock contention is the SAME documented class of loss
SIEM design §5.4 already accepts for validation failures and unwritable
paths -- what SEC-001 closes is a successfully-ACKNOWLEDGED event
(`emit()` already returned `True`) later silently vanishing, which never
happens once rotation+append is one atomic, lock-guarded unit.

Stale-lock self-heal is AGE-ONLY (no PID-liveness check, unlike
`registry.Lock`): this lock's critical section is always sub-millisecond in
the healthy case (a small JSON-lines file, capped at `MAX_EVENTS`), so ANY
lock file older than `_LOCK_STALE_AGE_S` (30s) is unambiguously abandoned
(a crashed holder), never a slow-but-live one -- the PID-liveness
machinery `registry.Lock` needs for its own multi-second-to-minutes
legitimate hold times would be over-engineering here.

See `tests/brain/test_siem_emit.py::
TestConcurrentMultiProcessStagingIntegrity::
test_concurrent_processes_at_cap_lose_no_successfully_reported_event` for
the direct multi-PROCESS (real `subprocess`, not threads) regression proof:
seeds the staging file already AT the `MAX_EVENTS` cap (forcing every single
call, from every worker process, to trim-and-rewrite -- Toji's own "at the
cap" scenario), then asserts no successfully-reported event ever vanishes.

===========================================================================
D6a -- WINDOWS PermissionError RACE ON THE LOCK-FILE CREATE (rule-10c
LOAD-ONLY FAILURE ROOT CAUSE, ISS-SIEMEMITLOAD-9.13.0-001, 2026-09-07)
===========================================================================
D6's lock-acquisition retry loop originally caught ONLY `FileExistsError`
as "another holder already has this lock, retry." Under real multi-process
contention on Windows, the SAME race for the SAME `os.open(O_CREAT |
O_EXCL | O_WRONLY)` pathname can instead surface as `PermissionError`
(WinError 5 / ERROR_ACCESS_DENIED) rather than `FileExistsError` (WinError
80 / ERROR_FILE_EXISTS) -- `CreateFileW`'s `CREATE_NEW` disposition can
return ACCESS_DENIED when the target name is transiently unavailable (a
sibling process's create/write/close/unlink cycle caught mid-flight, or a
filesystem filter driver -- antivirus, OneDrive's cloud-sync filter --
briefly holding the name). Before this fix, that `PermissionError` fell
straight through the retry loop into `emit()`'s outer catch-all and counted
as an unconditional dropped event -- not retried the way the identical race
already was when it happened to surface as `FileExistsError`.

Discovered while root-causing a rule-10c load-only failure of
`TestConcurrentMultiProcessStagingIntegrity` on this codebase's real
(OneDrive-synced) working tree, where a real 4-worker-subprocess harness
(`tests/brain/_siem_stress_worker.py`, instrumented to classify every
internal failure by exact cause) is used to distinguish this
`PermissionError` race from the documented, accepted `_StagingLockTimeout`
fail-soft drop class (see the test's own `total_other_error_count`
assertion). NOTE (2026-09-08, rule 9a correction): an earlier draft of this
section cited specific iteration counts (an initial small-sample unloaded
repro followed by a longer clean run after the fix) from a session whose
own record was never written and does not exist -- those exact figures are
NOT re-asserted here because they cannot be independently re-verified.
What IS independently measured and quoted verbatim, with load disclosure,
in `.protocol-state/pending-appends/2026-09-08-yuuji-ISS-SIEMEMITLOAD-implementation.md`:
both the two directly-affected tests and the full `test_siem_emit.py` file
pass cleanly, repeatedly, standalone under ordinary conditions AND under
deliberately saturated (100% CPU, one spinner process per core) machine
load, with the test's own `total_other_error_count == 0` and full-accounting
assertions holding (zero unexplained internal failures) in every measured
run. The core D6/SEC-001 data-integrity guarantee (no successfully-reported
event is ever lost) held throughout -- this was never a re-opening of
SEC-001; it is a narrower reliability gap in how completely the retry loop
recognizes contention on Windows. See `tests/brain/test_siem_emit.py`'s own
D6a-referencing comments and that 2026-09-08 record for the full
repro/diagnosis/proof.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Closed enums -- LOCAL MIRROR of cortex/control/audit.py (D1 above). Content
# is byte-for-byte identical to that module's frozensets as of v9.13.0 UI-10;
# `tests/brain/test_siem_emit.py::TestAuditParity` enforces this never drifts.
# ---------------------------------------------------------------------------

EVENT_CLASSES = frozenset({"gate", "crypto", "agent", "system"})

SEVERITIES = frozenset({"info", "warning", "error", "critical"})

OUTCOMES = frozenset({"pass", "fail", "blocked", "overridden", "allowed", "denied"})

TYPE_CATALOGUE = frozenset(
    {
        "gate.result",
        "gate.override_used",
        "gate.validation_failed",
        "crypto.key_operation",
        "crypto.encryption_state_changed",
        "crypto.decrypt_failed",
        "crypto.index_job",
        "crypto.recovery_operation",
        "agent.entry_filed",
        "agent.status_tag",
        "agent.session_lifecycle",
        "system.integrity_drift",
        "system.hook_state_changed",
        "system.killswitch_activated",
        "system.killswitch_recovered",
        "system.telemetry_gap",
        "system.chain_reset",
        "system.ledger_purged",
        "system.export_gap",
        "gate.rotation_accepted",   # FEAT-RECORDROTATION-9.13.0-001: hash-proven rotation commit accepted, no override
        "system.record_rotated",    # FEAT-RECORDROTATION-9.13.0-001: engine rotated a protected record
        "system.rotation_forced",   # FEAT-RECORDROTATION-9.13.0-001: --force --confirm-irreversible used
        # v9.13.0 train row A6.2, SEC-CORTEXUI-9.13.0-066: owner verifier stored
        # WITHOUT the OS-keyring pepper (owner_identity._generate_pepper()'s
        # documented degraded fallback). Mirrored here per D1 -- this type is
        # emitted ONLY by the Tier-2 authoritative writer (cortex_ui's auth
        # service, via audit.record_event()), never by a Tier-1 gate, but D1's
        # contract is EXACT set equality with audit.py, not "the subset this
        # shim can emit", so it belongs here like every other Tier-2-only type
        # already in this set (crypto.decrypt_failed, crypto.index_job, ...).
        "crypto.keyring_pepper_fallback",
        # ISS-OWNERPASSWORDRECOVERY-9.13.0-001 Phase 1: owner login password
        # reset ceremony (`cortex_ui/launcher.py::
        # _run_reset_owner_password_cli()`). Mirrored here per D1 -- see
        # audit.py's own TYPE_CATALOGUE comment for the full "declared
        # sibling, not a reuse of crypto.recovery_operation" reasoning.
        "crypto.owner_password_reset",
        # AMD10-105: a first-run owner enrollment REFUSED because the install
        # ledger records a previous owner. Mirrored here per D1 -- see audit.py's
        # own TYPE_CATALOGUE comment for the full reasoning. Tier-2-only (emitted
        # by `owner_identity.enroll()` through `audit.record_event()`), but D1's
        # contract is EXACT set equality with audit.py.
        "crypto.owner_enroll_refused",
    }
)

SOURCE_COMPONENTS = frozenset(
    {
        "precommit_guard",
        "release_gate",
        "idgov_gate",
        "secret_scan",
        "notice_gate",
        "protocol_validation",
        "cortex_crypto",
        "cortex_index",
        "cortex_recovery",
        "agent_watcher",
        "session_monitor",
        "host_integrity",
        "killswitch",
        "siem_pipeline",
        "rotation_engine",
        # v9.13.0 train row A6.2, SEC-CORTEXUI-9.13.0-066: the owner-identity
        # enrollment path (cortex/control/owner_identity.py). Mirrored per D1,
        # same Tier-2-only reasoning as the type entry above.
        "owner_identity",
    }
)

_API_ERROR_TAXONOMY = frozenset(
    {
        "authentication_required",
        "authentication_failed",
        "session_expired",
        "csrf_rejected",
        "capability_denied",
        "step_up_required",
        "validation_failed",
        "resource_not_found",
        "revision_conflict",
        "operation_conflict",
        "cortex_unavailable",
        "cortex_locked",
        "cortex_degraded",
        "mirror_pending",
        "job_not_cancellable",
        "backup_required",
        "legal_acceptance_required",
        "theme_rejected",
        "rate_limited",
        "internal_failure",
    }
)

# "BACKUP_ACL_HARDENING_DEGRADED" (MEGUMI-P2-1 remediation,
# SEC-OWNERPWRESET-9.13.0-P2-001, 2026-09-19): mirror of
# `cortex/control/audit.py`'s identical addition -- see that module's
# comment for the full rationale. Parity enforced by
# `tests/brain/test_siem_emit.py::test_error_detail_codes_match`.
_CRYPTO_ERROR_SUBSET = frozenset({"DECRYPT_HMAC_MISMATCH", "BACKUP_ACL_HARDENING_DEGRADED"})

ERROR_DETAIL_CODES = frozenset(_API_ERROR_TAXONOMY | _CRYPTO_ERROR_SUBSET)

SCHEMA_VERSION = 1

# ---------------------------------------------------------------------------
# Field-shape validation -- LOCAL MIRROR of audit.py's private validators
# (D1). Same charset/length/rejection rules, same "strip, then reject if
# still oversized -- never truncate" discipline.
# ---------------------------------------------------------------------------

_BOUNDED_TEXT_ALLOWED_RE = re.compile(r"[A-Za-z0-9 .,;:()'\"\-_/]")
_BOUNDED_TEXT_MAX_LEN = 200

_PATH_SCOPE_ALLOWED_RE = re.compile(r"^[A-Za-z0-9 ._/\-]+$")
_PATH_SCOPE_MAX_LEN = 512
_PATH_SCOPE_BANNED_SEGMENTS = ("users", "home")

_ISSUE_ID_FAMILIES = (
    "SEC", "BUG", "FEAT", "IMPL", "CODE", "ISS", "TEST", "MF", "LL", "SF",
)
_ISSUE_ID_FAM = r"(?:" + "|".join(sorted(_ISSUE_ID_FAMILIES)) + r")"
_ISSUE_ID_SUB = r"[A-Z][A-Z0-9]{1,23}"
_ISSUE_ID_VER = r"\d+\.\d+\.\d+"
_ISSUE_ID_TAG = r"[A-Z][A-Z0-9]{0,23}"
_ISSUE_ID_SEQ = r"\d{3,}"
_ISSUE_ID_RE = re.compile(
    rf"^{_ISSUE_ID_FAM}-{_ISSUE_ID_SUB}"
    rf"(?:-{_ISSUE_ID_VER}(?:-{_ISSUE_ID_TAG}(?:-{_ISSUE_ID_TAG})*)?)?"
    rf"-{_ISSUE_ID_SEQ}\Z"
)
_ISSUE_ID_MAX_LEN = 64


class SiemEmitValidationError(ValueError):
    """Local validation error (D5). Never raised past `emit()`'s own
    catch-all boundary -- internal to `build_envelope()` and exposed at
    module level for direct testing only."""


def _reject_if_absolute_path(value: str) -> None:
    if value.startswith("/") or value.startswith("\\"):
        raise SiemEmitValidationError(
            "path_scope must be repo-relative; absolute paths are rejected "
            "(SEC-SIEM-9.13.0-011)"
        )
    if re.match(r"^[A-Za-z]:[\\/]", value):
        raise SiemEmitValidationError(
            "path_scope must be repo-relative; a drive-letter path is rejected "
            "(SEC-SIEM-9.13.0-011)"
        )
    if "~" in value:
        raise SiemEmitValidationError(
            "path_scope must not contain '~' (home-directory shorthand is "
            "rejected, SEC-SIEM-9.13.0-011)"
        )
    lowered_segments = re.split(r"[\\/]", value.lower())
    if any(seg in _PATH_SCOPE_BANNED_SEGMENTS for seg in lowered_segments):
        raise SiemEmitValidationError(
            "path_scope must not contain a 'Users'/'home' segment "
            "(SEC-SIEM-9.13.0-011)"
        )


def _validate_path_scope(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise SiemEmitValidationError("path_scope must be a non-empty string")
    if len(value) > _PATH_SCOPE_MAX_LEN:
        raise SiemEmitValidationError(
            f"path_scope exceeds max length {_PATH_SCOPE_MAX_LEN} "
            f"(rejected, never truncated)"
        )
    _reject_if_absolute_path(value)
    if not _PATH_SCOPE_ALLOWED_RE.match(value):
        raise SiemEmitValidationError(
            "path_scope contains characters outside the path-safe allowlist"
        )
    return value


def _validate_bounded_text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise SiemEmitValidationError(f"{field_name} must be a non-empty string")
    stripped = "".join(_BOUNDED_TEXT_ALLOWED_RE.findall(value))
    if len(stripped) > _BOUNDED_TEXT_MAX_LEN:
        raise SiemEmitValidationError(
            f"{field_name} exceeds max length {_BOUNDED_TEXT_MAX_LEN} after "
            f"charset stripping (rejected, never truncated)"
        )
    return stripped


def _normalize_issue_id(value: "str | None") -> "str | None":
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    if len(value) > _ISSUE_ID_MAX_LEN:
        return None
    if not _ISSUE_ID_RE.match(value):
        return None
    return value


def _validate_opaque(value: str, field_name: str, *, max_len: int = 256) -> str:
    if not isinstance(value, str) or not value:
        raise SiemEmitValidationError(f"{field_name} must be a non-empty string")
    if len(value) > max_len:
        raise SiemEmitValidationError(f"{field_name} exceeds max length {max_len}")
    if any(ord(ch) < 0x20 for ch in value):
        raise SiemEmitValidationError(f"{field_name} must not contain control characters")
    return value


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local_install_id(repo_root: "str | Path") -> str:
    """Mirror of `cortex/paths.py::install_id` (D2) -- identical algorithm,
    reimplemented to avoid importing the `cortex` package."""
    abspath = str(Path(repo_root).resolve()).lower()
    return hashlib.sha256(abspath.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Staging file location + rotation (SIEM design §4.2)
# ---------------------------------------------------------------------------

STAGING_DIR_NAME = ".protocol-state/telemetry"
STAGING_FILE_NAME = "gate-events.jsonl"
MAX_EVENTS = 2000
MAX_AGE_DAYS = 90


def _discover_repo_root(start: "Path | None" = None) -> Path:
    """Best-effort repo-root discovery: walk upward from `start` (default
    cwd) looking for a `.git` entry. Never raises -- falls back to `start`
    itself if no `.git` is found within a bounded number of levels (a
    detached/unusual invocation context, e.g. a git hook run against a
    worktree with an unusual layout, should still degrade gracefully rather
    than fail the caller)."""
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        if (candidate / ".git").exists():
            return candidate
    return here


def staging_path(repo_root: "str | Path | None" = None) -> Path:
    """Public helper: the Tier-1 staging file path for a given repo root
    (default: discovered from cwd). Exposed so callers (and tests) can
    inspect/pre-create the path without going through `emit()`."""
    root = Path(repo_root).resolve() if repo_root is not None else _discover_repo_root()
    return root / STAGING_DIR_NAME / STAGING_FILE_NAME


# ---------------------------------------------------------------------------
# Cross-process staging-file lock (D6, BUG-SIEMEMIT-9.13.0-SIEMROTATE-001 /
# SEC-001 remediation) -- see module docstring "D6" section for the full
# rationale and why this is a deliberately separate, smaller class than
# `scripts/idgov/registry.py::Lock`.
# ---------------------------------------------------------------------------

_LOCK_SUFFIX = ".lock"
_LOCK_RETRY_SLEEP_S = 0.02
_LOCK_MAX_WAIT_S = 0.5  # fail-soft budget -- never stall a gate for long
_LOCK_STALE_AGE_S = 30.0  # a rotate+append pass never legitimately takes this long


class _StagingLockTimeout(Exception):
    """Internal: the staging-file lock could not be acquired within the
    fail-soft wait budget. NEVER allowed past `emit()`'s own D3-item-1
    catch-all -- caught there exactly like any other internal failure and
    converted into a silent-drop `False` return."""


class _StagingLock:
    """Minimal, dependency-free, cross-process mutual-exclusion lock scoped
    to ONE staging file, covering the WHOLE rotate+append operation as one
    atomic unit (D6 / SEC-001 remediation). Same `os.open(O_CREAT |
    O_EXCL)` exclusive-create idiom `scripts/idgov/registry.py::Lock`
    already establishes for this repo -- proven Windows-safe there (no
    `msvcrt`/`fcntl` platform branch needed) -- but NOT a reuse of that
    class: see module docstring "D6" for why this call site needs a much
    smaller fail-soft wait budget and a simpler, age-only stale-lock
    self-heal instead of `registry.Lock`'s PID-liveness machinery."""

    def __init__(self, target_path: Path, *, max_wait_s: float = _LOCK_MAX_WAIT_S):
        self._lock_path = target_path.with_name(target_path.name + _LOCK_SUFFIX)
        self._max_wait_s = max_wait_s
        self._owned = False
        # SEC-SIEM-9.13.0-019 (Toji 2026-08-13 audit, SEC-002): the
        # ownership token this instance wrote into the lock file at
        # creation, so `__exit__` can verify it is removing the EXACT
        # instance it created -- never a same-pathname successor.
        self._token: "str | None" = None

    def _read_token(self) -> "str | None":
        """Best-effort read of whatever is currently on disk at
        `self._lock_path`. `None` on any I/O failure (missing file, a raced
        concurrent unlink, a transient permission error on Windows) --
        callers must treat that as "cannot confirm identity," never as an
        implicit match."""
        try:
            return self._lock_path.read_text(encoding="ascii")
        except OSError:
            return None

    def __enter__(self) -> "_StagingLock":
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self._max_wait_s
        while True:
            # A fresh, effectively-unique token per acquisition attempt
            # (pid + monotonic-safe wall-clock ns + a random component) --
            # `uuid` is already an allowed stdlib import for this module
            # (see TestDependencyFreeConstraint), no new dependency added.
            candidate_token = f"{os.getpid()}-{time.time_ns()}-{uuid.uuid4().hex}"
            try:
                fd = os.open(str(self._lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except (FileExistsError, PermissionError):
                # ISS-SIEMEMITLOAD-9.13.0-001: on Windows, a concurrent
                # `O_CREAT | O_EXCL` race for the SAME pathname can surface
                # as `PermissionError` (WinError 5 / ERROR_ACCESS_DENIED)
                # instead of `FileExistsError` (WinError 80 /
                # ERROR_FILE_EXISTS) -- CreateFileW's CREATE_NEW disposition
                # returns ACCESS_DENIED, not FILE_EXISTS, when the target
                # name is transiently unavailable (a sibling process's
                # create/write/close/unlink cycle caught mid-flight, or a
                # filesystem filter driver -- antivirus, OneDrive's cloud
                # sync filter -- holding a brief handle on the name).
                # BEFORE this fix, only `FileExistsError` was treated as
                # "another holder has this lock, retry" -- a `PermissionError`
                # fell straight through to `emit()`'s outer catch-all and
                # counted as an outright dropped event, even though it is
                # the SAME race this loop already knows how to handle by
                # retrying (see D6 in this module's docstring for the full
                # root-cause and reproduction). Verified via the real
                # multi-process (4 workers) stress harness
                # (`tests/brain/_siem_stress_worker.py`) both under ordinary
                # conditions and under deliberately saturated (100% CPU, 16
                # spinners) machine load: with this except-clause broadened,
                # the harness's own `total_other_error_count == 0` and
                # full-accounting assertions -- which would catch this exact
                # `PermissionError` racing `_StagingLock.__enter__` as an
                # unexplained failure if it fell through uncaught -- held in
                # every measured run, quoted verbatim with load disclosure
                # in the ISS-SIEMEMITLOAD-9.13.0-001 record (2026-09-08).
                # Treated identically to `FileExistsError` below: check
                # staleness, else back off and retry -- never an
                # unconditional hard failure for what is, in every observed
                # case, transient contention on the exact same lock name.
                # Stale-lock self-heal: a prior holder that crashed
                # mid-write (process kill, disk full) must not wedge every
                # future emit() call forever. Age-only (see class docstring
                # for why PID-liveness is unnecessary here).
                try:
                    age = time.time() - self._lock_path.stat().st_mtime
                except OSError:
                    age = 0.0  # raced with a concurrent release; retry below
                if age > _LOCK_STALE_AGE_S:
                    # Ownership-token guard (SEC-SIEM-9.13.0-019): read the
                    # token TWICE, back-to-back, immediately before
                    # unlinking. ABA/TOCTOU shape this closes: the true
                    # holder released the lock, THIS waiter observed it as
                    # stale from an earlier stat() call, and a NEW producer
                    # created a fresh, valid lock at the same pathname in
                    # the meantime -- unlinking by pathname alone (the old
                    # behavior) would silently destroy that new producer's
                    # valid lock. If the two back-to-back reads disagree,
                    # the instance we are looking at is no longer the one
                    # we decided was stale; skip the unlink and re-loop
                    # (the outer `while` re-evaluates from scratch, so a
                    # GENUINELY stale lock -- no concurrent replacement --
                    # is still reclaimed on the very next iteration).
                    first_token = self._read_token()
                    second_token = self._read_token()
                    if first_token is not None and first_token == second_token:
                        try:
                            self._lock_path.unlink()
                        except OSError:
                            pass
                        else:
                            continue  # reclaimed: try to take it straight away
                    # The lock could not be read, was replaced under us, or could not be removed: fall through
                    # to the deadline check and the sleep below. A bare `continue` here skipped both and spun
                    # for ever (Megumi PR #121 finding 94), which hung every emitter, pre-commit included.
                if time.monotonic() >= deadline:
                    raise _StagingLockTimeout(str(self._lock_path))
                time.sleep(_LOCK_RETRY_SLEEP_S)
                continue
            else:
                try:
                    os.write(fd, candidate_token.encode("ascii"))
                finally:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                self._owned = True
                self._token = candidate_token
                return self

    def __exit__(self, *exc_info) -> None:
        if self._owned and self._token is not None:
            # Ownership-token guard (SEC-SIEM-9.13.0-019): re-read the lock
            # file's content immediately before unlinking and compare
            # against the EXACT token this instance wrote at creation --
            # never trust the in-memory `_owned` flag alone. If a
            # stale-reclaim (or anything else) has already replaced this
            # file's content, it is no longer OUR lock instance and must
            # not be touched.
            current_token = self._read_token()
            if current_token == self._token:
                try:
                    self._lock_path.unlink()
                except OSError:
                    pass
        self._owned = False
        self._token = None


def _atomic_write_lines(path: Path, lines: "list[str]") -> None:
    """Write `lines` (one JSON line each) to `path` via a temp-file +
    `os.replace()` -- crash-safe: a partial write never corrupts the
    previously-durable staging file (a reader either sees the OLD complete
    content or the NEW complete content, never a half-written mixture).
    Independent of, and in addition to, the cross-process `_StagingLock`
    covering the whole rotate+append operation (D6): this closes a
    DIFFERENT, narrower failure mode (a crash mid-write corrupting the file
    on-disk) that the lock alone does not address."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}.{time.time_ns()}")
    content = ("\n".join(lines) + "\n") if lines else ""
    # `Path.write_text(newline=)` exists only from Python 3.10 (macOS's system Python is 3.9): open() takes it everywhere.
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    os.replace(str(tmp), str(path))


def _rotate_if_needed(path: Path, *, now: "datetime | None" = None) -> None:
    """FIFO evict-at-write (D4): drop lines older than MAX_AGE_DAYS, then
    cap the survivor count so the event about to be appended always has a
    slot within MAX_EVENTS. Never raises -- any failure to read/parse the
    existing file is treated as an empty/absent file (fail-soft applies to
    rotation exactly as it does to the append itself).

    Callers MUST hold `_StagingLock` for the duration of this call AND the
    `_append_line()` call that follows it (D6 / SEC-001 remediation) -- this
    function alone no longer closes the concurrent-rotation race; the lock
    scope covering both calls together does."""
    if not path.exists():
        return
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return

    kept = []
    for line in raw_lines:
        if not line.strip():
            continue
        keep = True
        try:
            obj = json.loads(line)
            occurred_at = obj.get("occurred_at")
            if occurred_at:
                dt = datetime.strptime(occurred_at, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc
                )
                if dt < cutoff:
                    keep = False
        except Exception:
            # Malformed line: cannot reason about its age -- keep it (never
            # silently drop content we can't classify; the FIFO count cap
            # below still bounds it).
            keep = True
        if keep:
            kept.append(line)

    if len(kept) >= MAX_EVENTS:
        kept = kept[-(MAX_EVENTS - 1):]

    if kept != raw_lines:
        _atomic_write_lines(path, kept)


def _append_line(path: Path, envelope: dict) -> None:
    """Append one JSON line to `path`. Callers MUST hold `_StagingLock` for
    the duration of this call AND the `_rotate_if_needed()` call that
    precedes it (D6 / SEC-001 remediation) -- a single process's OS-level
    append is not, by itself, what makes this safe under concurrent
    producers; the lock covering both operations together is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(envelope, sort_keys=True, separators=(",", ":"))
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")


# ---------------------------------------------------------------------------
# Envelope construction (SIEM design §3.2/§3.3) -- validates and returns a
# dict, or raises SiemEmitValidationError. NOT fail-soft by itself; `emit()`
# below is the fail-soft public entrypoint that wraps this.
# ---------------------------------------------------------------------------

def build_envelope(
    *,
    event_class: str,
    type: str,  # noqa: A002 -- matches audit.py's record_event() parameter name (D1 parity)
    severity: str,
    source_component: str,
    install_id: str,
    event_id: "str | None" = None,
    occurred_at: "str | None" = None,
    session_id: "str | None" = None,
    correlation_id: "str | None" = None,
    issue_id: "str | None" = None,
    outcome: "str | None" = None,
    error_detail_code: "str | None" = None,
    path_scope: "str | None" = None,
    override_reason: "str | None" = None,
    git_ref: "str | None" = None,
) -> dict:
    """Build one metadata-only envelope dict, closed-schema, keyword-only
    (no `**kwargs`) -- the SAME structural enforcement `audit.record_event()`
    uses (governing §7.1's "never passwords, keys, retrieved content,
    prompts, or memory bodies" rule, enforced at the Python call-boundary:
    passing `password=`/`content=`/`body=`/`message=` is a `TypeError`
    before any validation code runs, per D1). `prev_hash` is never a field
    here -- it is a `control.db`-side hash-chain concern (UI-80), out of
    scope for a portable staging-file envelope (SIEM design §3.2: "Not
    exported -- this is a local-store integrity mechanism, not part of the
    portable event").

    Raises `SiemEmitValidationError` on any malformed field."""
    if event_class not in EVENT_CLASSES:
        raise SiemEmitValidationError(
            f"event_class must be one of {sorted(EVENT_CLASSES)!r}, got {event_class!r}"
        )
    if type not in TYPE_CATALOGUE:
        raise SiemEmitValidationError(
            f"type {type!r} is not in the v9.13.0 TYPE_CATALOGUE"
        )
    if severity not in SEVERITIES:
        raise SiemEmitValidationError(
            f"severity must be one of {sorted(SEVERITIES)!r}, got {severity!r}"
        )
    if source_component not in SOURCE_COMPONENTS:
        raise SiemEmitValidationError(
            f"source_component {source_component!r} is not in the v9.13.0 "
            f"SOURCE_COMPONENTS catalogue"
        )

    install_id = _validate_opaque(install_id, "install_id")

    event_id = str(uuid.uuid4()) if event_id is None else _validate_opaque(event_id, "event_id")

    if occurred_at is not None:
        if not isinstance(occurred_at, str) or not occurred_at:
            raise SiemEmitValidationError("occurred_at must be a non-empty string")
    else:
        occurred_at = _utc_now_iso()

    if session_id is not None:
        session_id = _validate_opaque(session_id, "session_id")
    if correlation_id is not None:
        correlation_id = _validate_opaque(correlation_id, "correlation_id")

    issue_id = _normalize_issue_id(issue_id)

    if outcome is not None and outcome not in OUTCOMES:
        raise SiemEmitValidationError(
            f"outcome must be one of {sorted(OUTCOMES)!r} or None, got {outcome!r}"
        )
    if error_detail_code is not None and error_detail_code not in ERROR_DETAIL_CODES:
        raise SiemEmitValidationError(
            f"error_detail_code {error_detail_code!r} is not in the closed "
            f"ERROR_DETAIL_CODES taxonomy"
        )

    if path_scope is not None:
        path_scope = _validate_path_scope(path_scope)
    if override_reason is not None:
        override_reason = _validate_bounded_text(override_reason, "override_reason")
    if git_ref is not None:
        git_ref = _validate_bounded_text(git_ref, "git_ref")

    return {
        "event_id": event_id,
        "schema_version": SCHEMA_VERSION,
        "occurred_at": occurred_at,
        "event_class": event_class,
        "type": type,
        "severity": severity,
        "source_component": source_component,
        "install_id": install_id,
        "session_id": session_id,
        "correlation_id": correlation_id,
        "issue_id": issue_id,
        "outcome": outcome,
        "error_detail_code": error_detail_code,
        "path_scope": path_scope,
        "override_reason": override_reason,
        "git_ref": git_ref,
    }


# ---------------------------------------------------------------------------
# Public fail-soft entrypoint (SIEM design §5.4, binding on every emission
# point per this module's D3 above)
# ---------------------------------------------------------------------------

def emit(
    *,
    event_class: str,
    type: str,  # noqa: A002
    severity: str,
    source_component: str,
    repo_root: "str | Path | None" = None,
    install_id: "str | None" = None,
    event_id: "str | None" = None,
    occurred_at: "str | None" = None,
    session_id: "str | None" = None,
    correlation_id: "str | None" = None,
    issue_id: "str | None" = None,
    outcome: "str | None" = None,
    error_detail_code: "str | None" = None,
    path_scope: "str | None" = None,
    override_reason: "str | None" = None,
    git_ref: "str | None" = None,
    _staging_path_override: "str | Path | None" = None,
) -> bool:
    """Fail-soft public entrypoint (SIEM design §5.4). Validates and appends
    one envelope-conformant JSON line to the Tier-1 staging file. Returns
    `True` on success, `False` on ANY internal failure -- malformed fields,
    an unwritable staging path, a corrupt existing file, anything. NEVER
    raises past this call, per D3 item 1. This is the ONLY function real
    emission-point call sites (UI-73/74/75/77/78) are expected to call.

    `repo_root` defaults to a best-effort `.git`-upward discovery from cwd
    (see `_discover_repo_root`); `install_id` defaults to the D2 mirror
    computed from that root. `_staging_path_override` is a test-only escape
    hatch so callers (and this module's own test suite) can redirect writes
    away from the real repo's `.protocol-state/telemetry/` during tests --
    real call sites must never pass it."""
    try:
        resolved_root = (
            Path(repo_root).resolve() if repo_root is not None else _discover_repo_root()
        )
        resolved_install_id = (
            install_id if install_id is not None else _local_install_id(resolved_root)
        )
        envelope = build_envelope(
            event_class=event_class,
            type=type,
            severity=severity,
            source_component=source_component,
            install_id=resolved_install_id,
            event_id=event_id,
            occurred_at=occurred_at,
            session_id=session_id,
            correlation_id=correlation_id,
            issue_id=issue_id,
            outcome=outcome,
            error_detail_code=error_detail_code,
            path_scope=path_scope,
            override_reason=override_reason,
            git_ref=git_ref,
        )
        path = (
            Path(_staging_path_override)
            if _staging_path_override is not None
            else staging_path(resolved_root)
        )
        # D6 (BUG-SIEMEMIT-9.13.0-SIEMROTATE-001 / SEC-001 remediation): the
        # WHOLE rotate+append operation is one lock-guarded critical section
        # -- no concurrent sibling process can interleave a read-modify-write
        # in between these two calls. A lock-acquisition timeout
        # (_StagingLockTimeout) falls straight into this function's own
        # catch-all below, degrading to the SAME silent-drop-and-return-
        # False behavior every other internal failure already gets.
        with _StagingLock(path):
            _rotate_if_needed(path)
            _append_line(path, envelope)
        return True
    except Exception:
        # D3 item 1: the fail-soft contract is absolute -- an emission
        # failure must NEVER break the host gate/hook. No logging call is
        # made here deliberately: a logging call that itself fails (e.g. a
        # full disk, the same condition that likely caused THIS failure)
        # would reintroduce exactly the risk this boundary exists to
        # eliminate. Silent-drop is the documented, correct behavior
        # (SIEM design §5.4 item 4).
        return False


if __name__ == "__main__":
    # Minimal manual smoke invocation: `python scripts/siem_emit.py` emits
    # one system.telemetry_gap-shaped... actually a harmless gate.result
    # event against the real repo root, for a human to eyeball the staging
    # file. Not used by any test or hook -- convenience only.
    ok = emit(
        event_class="gate",
        type="gate.result",
        severity="info",
        source_component="protocol_validation",
        outcome="pass",
    )
    print(f"emit() -> {ok}; staging file: {staging_path()}")
