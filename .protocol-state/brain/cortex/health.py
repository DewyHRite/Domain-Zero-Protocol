"""Cortex health/status computation helpers (Health domain).

UI-01a (v9.13.0): relocated from brain.py's CLI layer per the UI-01 domain
extraction audit (.superpowers/sdd/2026-08-09-cortex-ui-engineering-plan/
task-UI-01-report.md §3/§7 item 1). No dedicated Health module existed prior
to this; the audit flagged `_build_storage_status`/`_get_backup_info`/
`_compute_availability_status` as pure computation with no existing home, so
this module is new (added to scripts/distro/publish-manifest.yaml in the
same commit per the Scope-1 manifest-completeness gate).

All three functions here are pure computation: zero print/sys.exit/argparse/
sys.argv. brain.py's `_status()` CLI wrapper (`brain status` / `brain status
--json`) calls these and renders the returned dicts/strings to stdout/JSON.

UI-01b (v9.13.0): added `build_status()` -- the full compute/render split of
brain.py's `_status()` handler itself (the one function in this tranche where
computation and print/json.dumps were genuinely interleaved, not just
CLI-adjacent). Composes the three functions above plus freshness/posture/
encryption-status computation. brain.py's `_status()` is now a thin renderer
of the dict this function returns.
"""
from __future__ import annotations

import datetime
import os
import re
import sqlite3
import sys
from pathlib import Path

from .store import SUPPORTED_SCHEMA, Store


# ISS-HOOKNOPYFOUND-9.13.0-001 (2026-09-16), surfacing half.
#
# The auto-index hook (scripts/brain-index-hook.ps1 / .sh) is fail-soft BY
# DESIGN -- it must never block session end -- so every one of its refusals
# ends its life as a line in index.log and nothing more. Measured on the
# reference machine: four consecutive "index hook skipped; no python3/python
# interpreter found on PATH" entries, auto-indexing dead for the whole
# session, and nothing a user would ever look at said so. Fixing the
# interpreter discovery makes that rarer; it does not make it OBSERVABLE, and
# the next cause of a dead hook will be a different one.
#
# `brain status` is where a user (and every agent, per root CLAUDE.md and
# protocol/skills/brain.md) is instructed to look before relying on Cortex.
# This reads the hook's own log and reports its last outcome there.
#
# Classification is by the SHIPPED log wordings, which are written in exactly
# two places -- Write-CortexHookLog in brain-index-hook.ps1 / the printf lines
# in brain-index-hook.sh, and cortex/index_lock.py's delegated lock messages.
# Benign-but-skip-shaped outcomes are deliberately NOT warnings: a status line
# that cries wolf on an ordinary concurrent run is a status line users learn
# to scroll past, which would defeat the entire point of adding it.
_HOOK_BENIGN_MARKERS = (
    "concurrent run",          # index_lock.py: another indexer holds the lock
    "reaping stale lock",      # index_lock.py: recovering, then proceeding
    "another indexer holds brain.db",  # SEC-INDEXHOOKKILL-9.13.0-002 contention line
    "not inside a git repository",  # correct no-op, not a malfunction
)
_HOOK_WARNING_MARKERS = (
    "index hook skipped;",
    "index hook failed",
    "index hook timed out",
    "index hook exited with code",  # only ever logged for a NONZERO code
    "no progress for",
    # CODE-EXITCODEBENIGN-9.13.0-P3-001 (Megumi P3-6, 2026-09-16): the hook's
    # THIRD exit path. On a host where the `.Handle` touch or the `ExitCode`
    # read fails (both swallowed by a bare catch), brain-index-hook.ps1 logs
    # "index hook finished; exit code unavailable from this PowerShell host".
    # The run FINISHED; its outcome is UNKNOWN -- which is not the same thing
    # as in flight. Left to the in_progress default, every run on such a host,
    # good or bad, was silent forever -- on the only host stock Windows ships.
    # "Unknown" is reported as a warning because a diagnostic that cannot tell
    # the user whether their index succeeded has not done its job.
    "exit code unavailable",
    "warning:",
)
_HOOK_OK_MARKERS = ("index hook succeeded",)
# Enough to span many runs' worth of lines; small enough that reading it costs
# nothing on a multi-megabyte log.
_HOOK_LOG_TAIL_BYTES = 65536
# Detail lines that ELABORATE the outcome line immediately above them rather
# than being an outcome themselves. Skipping these is not cosmetic: the
# failure path logs "index hook exited with code 3" and THEN "index hook
# stderr: ...", so a newest-line-wins scan that stopped at the stderr line
# would classify every genuine indexing failure as benign -- the exact
# masking this feature exists to prevent.
_HOOK_DETAIL_PREFIXES = (
    "index hook stderr:",
    "index hook: interpreter ",
    "index hook: launched pid ",
)


# CODE-HOOKSTAMPORDER-9.13.0-P3-001 (AMD10-145): index.log stamps are ordered by the INSTANT they name, not by
# string. One machine does not mean one offset: across a DST fall-back a 01:30:00-05:00 line (06:30Z, newer)
# sorts BELOW a 01:45:00-04:00 line (05:45Z). The stamps the Windows hook writes carry 7 fractional digits
# (`Get-Date -Format o`), which `datetime.fromisoformat()` rejects below Python 3.11 -- a naive fix would fall
# back to string order silently -- so the stamp is parsed by hand, the fraction truncated to microseconds.
_HOOK_STAMP_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:[.,](\d+))?(Z|[+-]\d{2}:\d{2})?$"
)


def _parse_hook_stamp(stamp: str) -> "datetime.datetime | None":
    """The UTC instant an index.log stamp names, or None when it cannot be parsed (the caller then falls
    back to string order for that pair). A stamp with no offset is read as local time."""
    match = _HOOK_STAMP_RE.match(stamp or "")
    if match is None:
        return None
    date_part, time_part, fraction, zone = match.groups()
    micro = (fraction or "")[:6].ljust(6, "0")
    try:
        naive = datetime.datetime.fromisoformat(f"{date_part}T{time_part}.{micro}")
        if zone is None:
            return naive.astimezone(datetime.timezone.utc)
        if zone == "Z":
            return naive.replace(tzinfo=datetime.timezone.utc)
        sign = 1 if zone[0] == "+" else -1
        offset = datetime.timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6]))
        return naive.replace(tzinfo=datetime.timezone(sign * offset)).astimezone(datetime.timezone.utc)
    except (ValueError, OverflowError):
        return None


def _stamp_is_newer(candidate: str, current: str) -> bool:
    """True when `candidate` names a strictly later instant than `current` (string order only when either
    stamp cannot be parsed). Ties are not newer, so the data dir (checked first) keeps a tie."""
    a, b = _parse_hook_stamp(candidate), _parse_hook_stamp(current)
    if a is not None and b is not None:
        return a > b
    return candidate > current


def _hook_log_candidates(data_dir: Path) -> list[Path]:
    """Both places the hooks write index.log.

    The data dir is the normal destination -- but the hook can only resolve it
    by RUNNING Python, so the one failure that matters most here (no usable
    interpreter) is logged BEFORE the data dir is known, to the platform
    fallback root instead. A reader that looks only in the data dir finds
    nothing and reports all-clear, which is precisely the silence this exists
    to break. Mirrors Write-CortexHookLog's own fallback
    (`Join-Path $env:LOCALAPPDATA "dzp-cortex"`) and brain-index-hook.sh's
    (`${LOCALAPPDATA:-$HOME/.local/share}/dzp-cortex`).
    """
    candidates = [Path(data_dir) / "index.log"]
    root = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if not root:
        home = os.environ.get("HOME") or os.path.expanduser("~")
        root = str(Path(home) / ".local" / "share")
    fallback = Path(root) / "dzp-cortex" / "index.log"
    if fallback not in candidates:
        candidates.append(fallback)
    return candidates


def _last_hook_line(path: Path) -> tuple[str, str] | None:
    """Return (iso_timestamp, message) for the newest classifiable hook line.

    Scans from the END so a large log costs little, and stops at the first
    line that says something about an OUTCOME. Lines are
    "<iso-8601> <message>"; anything not in that shape is skipped rather than
    guessed at.
    """
    try:
        # Bounded tail read: only the end of the log can matter, and index.log
        # grows without limit over an install's lifetime. Opened in binary so
        # the seek is exact; the first (possibly partial) line of the window is
        # dropped below by the timestamp-shape check.
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - _HOOK_LOG_TAIL_BYTES))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    for raw in reversed(text.splitlines()):
        line = raw.strip()
        if not line or " " not in line:
            continue
        stamp, _, message = line.partition(" ")
        if "T" not in stamp or not stamp[:4].isdigit():
            continue
        lowered = message.lower()
        if not lowered.startswith(("index hook", "warning")):
            continue
        if any(lowered.startswith(prefix) for prefix in _HOOK_DETAIL_PREFIXES):
            continue
        return stamp, message
    return None


def index_hook_health(data_dir) -> dict:
    """Latest auto-index-hook outcome, for `brain status`.

    Returns {"state", "message", "at", "log"} where state is one of:
      "ok"          -- the last thing the hook did was succeed
      "warning"     -- the last thing it did was refuse, fail, or get killed
      "in_progress" -- it launched and no outcome was recorded (the ORDINARY
                       session-end shape since BUG-HOOKSTDERRDEATH-9.13.0-001:
                       the host is torn down and the child, which now survives
                       that, finishes on its own). Never a warning -- calling
                       the normal path a failure is how a warning gets ignored.
      "unknown"     -- no hook log anywhere (e.g. the hook was never installed)
    """
    newest: tuple[str, str, Path] | None = None
    for candidate in _hook_log_candidates(Path(data_dir)):
        found = _last_hook_line(candidate)
        if found is None:
            continue
        stamp, message = found
        # Ordered by the parsed INSTANT (CODE-HOOKSTAMPORDER-9.13.0-P3-001): string order on ISO-8601 is only
        # correct within one offset, and one machine does not mean one offset (DST). Ties keep the data dir
        # (checked first).
        if newest is None or _stamp_is_newer(stamp, newest[0]):
            newest = (stamp, message, candidate)
    if newest is None:
        return {"state": "unknown", "message": None, "at": None, "log": None}

    stamp, message, path = newest
    lowered = message.lower()
    if any(marker in lowered for marker in _HOOK_BENIGN_MARKERS):
        state = "in_progress"
    elif any(marker in lowered for marker in _HOOK_WARNING_MARKERS):
        state = "warning"
    elif any(marker in lowered for marker in _HOOK_OK_MARKERS):
        state = "ok"
    else:
        state = "in_progress"
    return {"state": state, "message": message, "at": stamp, "log": str(path)}


def build_storage_status(cfg: dict, store: Store) -> dict:
    """WI-S3-7 (v9.7.0); relocated here UI-01a.

    Build the storage advisory object for `brain status --json`.

    NON-NEGOTIABLE: storage is ALWAYS advisory -- it NEVER affects exit codes
    or fail-closed behavior, even under --strict or when over_budget=True.

    Keys:
      budget_mb              -- configured storage_budget_mb (None = unlimited)
      used_mb                -- current on-disk DB size in MB
      over_budget             -- True iff budget_mb is set AND used_mb > budget_mb
      compaction_recommended -- True iff used_mb > compaction_threshold_mb
                                OR (budget_mb is set AND used_mb > budget_mb * fraction)
    """
    used_mb: float = store._db_size_mb()
    budget_mb = cfg.get("storage_budget_mb")  # None or positive int
    threshold_mb = float(cfg.get("compaction_threshold_mb", 200))
    fraction = float(cfg.get("compaction_budget_fraction", 0.8))

    over_budget: bool = (
        budget_mb is not None and used_mb > float(budget_mb)
    )

    compaction_recommended: bool = used_mb > threshold_mb
    if budget_mb is not None and used_mb > float(budget_mb) * fraction:
        compaction_recommended = True

    return {
        "budget_mb": budget_mb,
        "used_mb": used_mb,
        "over_budget": over_budget,
        "compaction_recommended": compaction_recommended,
    }


def get_backup_info(data_dir: Path) -> dict:
    """SEC-CORTEX-ACCESS-009 (v9.7.1); relocated here UI-01a.

    Collect backup metadata for `brain status`.

    Returns a dict with:
      count              -- number of brain-*.db files in data_dir/backups/
      most_recent_backup -- ISO-8601 timestamp from the newest filename (or None)
      backups_dir        -- str path to data_dir/backups/
    """
    backups_dir = data_dir / "backups"
    if not backups_dir.exists():
        return {
            "count": 0,
            "most_recent_backup": None,
            "backups_dir": str(backups_dir),
        }
    files = sorted(backups_dir.glob("brain-*.db"))
    most_recent: str | None = None
    if files:
        # Filename is brain-<ISO8601>.db; extract timestamp from name
        name = files[-1].stem  # brain-2026-06-18T153753
        if name.startswith("brain-"):
            most_recent = name[6:]  # strip "brain-" prefix
    return {
        "count": len(files),
        "most_recent_backup": most_recent,
        "backups_dir": str(backups_dir),
    }


def get_mirror_info(mirror_dir: "Path | None") -> dict:
    """Remediation round 3 (Megumi NEWID-E / SEC-DATADIRGUARD-9.13.0-P3-006):
    collect G3 backup-mirror metadata for `brain status`, mirroring
    `get_backup_info()`'s own shape for the primary (in-dir) backups.

    `mirror_dir` is `None` when the mirror location could not be resolved at
    all (e.g. an R3-3 containment misconfiguration) -- reported as its own
    distinct state, never silently folded into "no backups yet".

    Returns a dict with:
      resolved            -- bool, whether `mirror_dir` was given (non-None)
      count                -- number of brain-*.db files in mirror_dir (0 if unresolved/absent)
      most_recent_mirror   -- ISO-8601 timestamp from the newest filename (or None)
      mirror_dir           -- str path (or None when unresolved)
    """
    if mirror_dir is None:
        return {"resolved": False, "count": 0, "most_recent_mirror": None, "mirror_dir": None}
    if not mirror_dir.exists():
        return {"resolved": True, "count": 0, "most_recent_mirror": None, "mirror_dir": str(mirror_dir)}
    files = sorted(mirror_dir.glob("brain-*.db"))
    most_recent: "str | None" = None
    if files:
        name = files[-1].stem  # brain-2026-06-18T153753
        if name.startswith("brain-"):
            most_recent = name[6:]
    return {
        "resolved": True,
        "count": len(files),
        "most_recent_mirror": most_recent,
        "mirror_dir": str(mirror_dir),
    }


def mirror_health(backup_info: dict, mirror_info: dict) -> dict:
    """Remediation round 3 (Megumi NEWID-E / SEC-DATADIRGUARD-9.13.0-P3-006):
    spec G3's own text ("`brain status` reports mirror health; a missing or
    stale mirror is a WARNING at session start") was unimplemented AND, unlike
    every other deliberately-deferred item, not disclosed as such in
    `CORTEX_DATA_SAFETY.md`'s own "not yet covered" list -- a silent gap, not
    a disclosed one. This function computes the advisory verdict; the caller
    decides whether/how to print it (matching `index_hook_health()`'s own
    compute/render split).

    NEVER affects `ok`/`stale`/any exit code -- purely advisory, like
    `storage` and `index_hook` above.

    Returns {"state", "message"} where state is one of:
      "unknown" -- the mirror location itself could not be resolved (e.g. an
                   R3-3 containment misconfiguration) -- cannot even ask
                   whether it is stale.
      "ok"      -- nothing to mirror yet (zero primary backups), OR the
                   mirror's newest backup matches the primary's newest.
      "missing" -- primary backups exist but the mirror has none at all.
      "stale"   -- both have backups, but the mirror's newest does not match
                   the primary's newest (a backup has run since the last
                   successful mirror).
    """
    if not mirror_info.get("resolved"):
        return {
            "state": "unknown",
            "message": (
                "backup mirror location could not be resolved -- G3's "
                "off-directory protection cannot be verified (check your "
                "backup.mirror_dir configuration)"
            ),
        }
    if backup_info["count"] == 0:
        # Nothing has been backed up yet at all -- an empty mirror is
        # expected, not a warning.
        return {"state": "ok", "message": None}
    if mirror_info["count"] == 0:
        return {
            "state": "missing",
            "message": (
                f"{backup_info['count']} primary backup(s) exist but the G3 "
                f"backup mirror ({mirror_info['mirror_dir']}) has none -- "
                "disaster-recovery protection is not currently active"
            ),
        }
    if mirror_info["most_recent_mirror"] != backup_info["most_recent_backup"]:
        return {
            "state": "stale",
            "message": (
                f"newest primary backup ({backup_info['most_recent_backup']}) "
                f"has not been mirrored yet (newest mirror: "
                f"{mirror_info['most_recent_mirror']}) -- run a backup to "
                "refresh the G3 mirror"
            ),
        }
    return {"state": "ok", "message": None}


def compute_availability_status(data_dir: Path) -> str:
    """SEC-CORTEX-ACCESS-010 (v9.7.1); relocated here UI-01a.

    Compute availability_status.

    Returns one of: 'ok' | 'degraded' | 'unavailable'

    'unavailable' -- brain.db cannot be opened (set externally before calling
                     this helper when SchemaTooNewError/SchemaMismatchError/
                     connect failure is detected). This helper returns
                     'degraded' or 'ok' only.

    'degraded'    -- DB opens but integrity-fail.flag is present in data_dir.

    'ok'          -- DB opens and no flag present.
    """
    flag = data_dir / "integrity-fail.flag"
    if flag.exists():
        return "degraded"
    return "ok"


# AMD10-102a2 round 1 (Megumi finding 7): `index.lock` is a same-user-writable file, so the `kind` it records is
# free text. The health body shows only a member of this closed set (every kind a Cortex operation actually
# writes); anything else, or a non-string, is reported as the fixed word "other".
_KNOWN_LOCK_KINDS = frozenset({"indexer", "rebuild-job", "backup", "restore", "compact", "reset", "forget"})
_LOCK_KIND_OTHER = "other"
_LOCK_KIND_MAX_LEN = 32


def _safe_lock_kind(raw: object) -> str:
    """Map a recorded lock `kind` to the closed set above; unknown or malformed -> "other". The comparison input
    is length-capped first so a hostile multi-megabyte value is never compared or echoed."""
    if not isinstance(raw, str):
        return _LOCK_KIND_OTHER
    candidate = raw[:_LOCK_KIND_MAX_LEN]
    return candidate if candidate in _KNOWN_LOCK_KINDS and len(raw) <= _LOCK_KIND_MAX_LEN else _LOCK_KIND_OTHER


def index_activity(data_dir: Path) -> dict:
    """AMD10-102a2 (ISS-CORTEXINDEXBLOCKSUI-9.13.0-001 closure item 2): is an index run in progress RIGHT NOW, from
    real signals only -- a fresh `index.lock` (and the `kind` its holder recorded) and the in-flight marker
    `index-inflight.json` that `cortex_trigger` writes. Returns
    `{"active": bool, "lock": {"kind": str, "age_s": int} | None, "source": "index_lock" | "inflight" | None}`.

    `index.lock` is also held by a backup, a restore, a compact, a reset and a forget (Megumi 102a1 finding 15), so the
    lock's KIND decides: only an indexing kind (`indexer`, or the UI's `rebuild-job`) makes `active` true; another kind is
    reported in `lock` (so a caller can say "a backup is using the index") without claiming an index run. A stale lock
    (its holder provably dead, or old with a holder that cannot be verified live) is not reported. No pid and no path are returned. Never raises: an unreadable signal
    reads as "not indexing".

    ISS-INDEXBLIND-9.13.1-P2-001: an active run that holds `index.lock` and has published its counts adds
    `"progress": {"phase", "files_done", "files_total", "age_s"}`. The key is absent otherwise."""
    try:
        from . import index_lock as _il

        base = Path(data_dir)
        lock_path = base / _il.LOCK_FILE_NAME
        lock = None
        holder = _il.holder_summary(lock_path)
        if holder is not None and not _il.lock_is_stale(lock_path):
            lock = {"kind": _safe_lock_kind(holder.get("kind") or _il.KIND_INDEXER), "age_s": int(holder.get("age_s") or 0)}
        indexing_kinds = (_il.KIND_INDEXER, _il.KIND_REBUILD_JOB)
        if lock is not None and lock["kind"] in indexing_kinds:
            active = {"active": True, "lock": lock, "source": "index_lock"}
            progress = _il.read_progress(base)
            if progress is not None:
                active["progress"] = progress
            return active
        if _il.inflight_marker_holder(base) is not None:
            return {"active": True, "lock": lock, "source": "inflight"}
        return {"active": False, "lock": lock, "source": None}
    except Exception:  # noqa: BLE001 - an advisory signal must never break `brain status`
        return {"active": False, "lock": None, "source": None}


_PERMISSION_CHECKED_DIR_NAMES = ("control", "launcher")


def _owner_only_check_possible() -> bool:
    """ISS-PERMHEALTHNOACL-9.13.0-P3-001: can the owner-only verdict be computed on this host at all?

    On Windows `recovery.verify_owner_only` needs pywin32 (an optional extra) and a resolvable account identity, and
    it answers False on ANY exception -- so without them every directory read as "not owner-only" and the owner was
    sent to `brain repair-perms` for a problem nobody had measured. Elsewhere the check is a plain stat and is
    always possible. Never raises."""
    if sys.platform != "win32":
        return True
    try:
        import win32api  # type: ignore[import-not-found]
        import win32security  # type: ignore[import-not-found]

        win32security.LookupAccountName("", win32api.GetUserName())
        return True
    except Exception:  # noqa: BLE001 - unavailable is exactly what is being reported
        return False


def permissions_health(data_dir) -> dict:
    """ISS-REPAIRPERMSREACH-9.13.0-001, status-check half (AMD10-145): report the Cortex UI's two most sensitive
    directories -- `control` (control.db owner identity and SIEM) and `launcher` (state and secret-delivery
    files) -- when they exist and are NOT owner-only, and name the sanctioned fix, `brain repair-perms`.

    Advisory only: it NEVER affects `ok`, `stale` or any exit code, and never raises. Two stat-class calls, so
    it is safe in the cheap status form. Returns {"state", "message", "not_owner_only", "control_dir",
    "launcher_dir"}; state is "ok", "warning" or "unknown" (the check itself could not run).
    """
    base = {"state": "ok", "message": None, "not_owner_only": [], "control_dir": False, "launcher_dir": False}
    could_not_verify = {
        **base,
        "state": "unknown",
        "message": (
            "owner-only permission check could not run on this host; the control and launcher directories were "
            "not verified (nothing was found wrong, so there is nothing to repair)"
        ),
    }
    try:
        from . import recovery as _recovery

        loose: list[str] = []
        _checkable: "bool | None" = None  # probed once, and only if a directory exists to check
        for name in _PERMISSION_CHECKED_DIR_NAMES:
            target = Path(data_dir) / name
            if not os.path.lexists(target) or os.path.islink(target):
                continue
            if _checkable is None:
                _checkable = _owner_only_check_possible()
            if not _checkable:
                # "could not verify" is NOT "not owner-only": no loose directory is reported and no repair is advised
                return could_not_verify
            if not _recovery.verify_owner_only(target):
                loose.append(str(target))
                base[f"{name}_dir"] = True
    except Exception:
        return could_not_verify
    if not loose:
        return base
    named = [label for label, key in (("control dir", "control_dir"), ("launcher dir", "launcher_dir")) if base[key]]
    base["state"] = "warning"
    base["not_owner_only"] = loose
    base["message"] = (
        f"{' and '.join(named)} not owner-only (control.db owner identity and SIEM, launcher state and "
        "secret-delivery files); fix with `brain repair-perms` (dry run), then `brain repair-perms --yes`"
    )
    return base


def build_status(repo: Path, cfg: dict, store: Store, *, allow_unsafe: bool = False,
                 freshness: bool = True, posture_probe: bool = True) -> dict:
    """UI-01b (v9.13.0): relocated from brain.py's `_status()` CLI handler.

    Build the full status dict for `brain status` / `brain status --json`.
    Pure computation -- zero print/json.dumps/sys.exit in this function's own
    source. The `--fail-on-stale` exit code is a rendering decision (whether to
    add an "exit_code" key and which message to print) computed by the CLI
    wrapper from this dict's "stale" key, not embedded here.

    SEC-CORTEX-ENC-007 (v9.8.0): store.count()/vec_version()/get_meta("last_index")
    are guarded against DatabaseError so a keyed Store that cannot open the DB
    (wrong key, corruption after encryption, or any residual plaintext-open
    failure) degrades to a typed "db_error" field rather than raising out of
    this function. This is belt-and-suspenders: the locked-key fast-path in
    brain.py's main() already short-circuits before build_status() is reached
    when the key is unavailable. This guard covers the case where the key
    resolves but the keyed DB is still unreadable.

    UI-01b note: the original `_status()` also imported `cortex.crypto` but
    never referenced it in the function body (dead import). Dropped here --
    verified behavior-identical via the full pre/post test-suite run, not
    assumed.

    AMD10-102b1 (ISS-CORTEXSTATUSTIMEOUT-9.13.0-001, Maki R10): `freshness=False` is the CHEAP form
    (`brain status --no-freshness`). The freshness walk (`ingest.freshness_summary`, a `discover()`
    filesystem walk plus one source-state lookup per file) measures 13-14 s on the live install and is
    the only expensive part of this function; callers that need `db`, `last_index` and the health
    fields (the lifecycle trigger's launch gate) must not pay for it. The cheap form still reports
    every non-walk field, drops the three walk counts, and says so: `freshness` is "skipped" and
    `stale` is None (not False) unless the index is empty, because a staleness that was not measured
    must never read as "not stale". The cheap form also skips the OS disk-encryption probe
    (`posture.disk_encryption` is "skipped"): X5 measured it at 5.1 s of a 6.6 s cheap call, because the
    probe's cache is per process. The default (True) is byte-identical to the previous behaviour.
    """
    from . import ingest as _ingest
    from . import paths as _paths
    from .posture import posture_advisory as _posture_advisory

    db = _paths.db_path(repo, cfg)
    data_dir_path = _paths.data_dir(repo, cfg, allow_unsafe=allow_unsafe)

    _db_error: Exception | None = None
    try:
        chunks = store.count()
        vec_ver = store.vec_version()
        last_index = store.get_meta("last_index")
    except Exception as _exc:
        _db_error = _exc
        chunks = 0
        vec_ver = "unavailable"
        last_index = None
    data = {
        "ok": _db_error is None,
        "db": str(db),
        "chunks": chunks,
        "dim": store.dim,
        "model": cfg["model"],
        "vec_version": vec_ver,
        "last_index": last_index,
    }
    if _db_error is None and not freshness:
        data["freshness"] = "skipped"
        data["stale"] = True if chunks == 0 else None
    elif _db_error is None:
        _freshness = _ingest.freshness_summary(repo, cfg, store)
        data.update(_freshness)
        data["stale"] = chunks == 0 or bool(_freshness["stale"])
    else:
        data["stale"] = True
        data["db_error"] = str(_db_error)
    # ISS-CORTEXSTARTUPSTATE-9.13.0-001 (backend half) / ISS-CORTEXINDEXBLOCKSUI-9.13.0-001:
    # a real, non-fabricated `startup` phase signal -- see the design
    # ruling `.protocol-state/pending-appends/2026-09-08-nobara-
    # CORTEXSTARTUPSTATE-ruling.md` sec2. `phase` is one of Nobara's closed
    # 5-member enum (booting/unlocking/ingesting/migrating/ready);
    # "booting" and "unlocking" are deliberately NOT set here -- per that
    # ruling's own sec2 findings, "booting" is a pre-listening-process
    # signal this HTTP-reachable function structurally cannot observe
    # (nothing can ask a process that has not started listening yet), and
    # "unlocking" is left unimplemented: `CortexKeyUnavailableError`
    # already short-circuits BEFORE `build_status()` is ever reached, at
    # `brain.py` `main()`'s fast-path (see this function's own
    # `encryption_status` comment above) -- converting that into a
    # transient "warming" phase risks masking a genuine
    # needs-owner-action state, which was not verified safe within this
    # task's scope and is left as a disclosed follow-up, not silently
    # done.
    if _db_error is not None:
        # A locked-database read is the only db_error case this function
        # can honestly attribute to a real, named phase. Any OTHER
        # db_error (corruption, wrong key, disk failure) is left with
        # `startup=None` rather than force-fit into a phase that would
        # misdescribe it -- the pre-existing `ok`/`db_error` fields above
        # already communicate that condition accurately.
        if isinstance(_db_error, sqlite3.OperationalError) and "locked" in str(_db_error).lower():
            data["startup"] = {
                "phase": "ingesting",
                "detail": {"reason": "database_locked"},
            }
        else:
            data["startup"] = None
    else:
        _schema_current = getattr(store, "_active_schema", None)
        if _schema_current is not None and _schema_current < SUPPORTED_SCHEMA:
            # ISS-MIGRATINGSTUCK-9.13.1-P1-001: the store works at its own schema and nothing upgrades it on its own,
            # so this is a ready store with an upgrade on offer, never a "migrating" phase a caller would wait out.
            data["startup"] = {
                "phase": "ready",
                "detail": {
                    "reason": "schema_upgrade_available",
                    "schema_current": _schema_current,
                    "schema_required": SUPPORTED_SCHEMA,
                },
            }
        else:
            data["startup"] = {"phase": "ready", "detail": {}}
    # AMD10-102a2: the `indexing` block from real signals (index.lock + its recorded kind, the in-flight marker). A
    # healthy "ready" store that is being indexed right now reports `ingesting` (reason `index_in_progress`) so a
    # caller can show "indexing, this can take a few minutes" instead of a plain ready/stale; a locked-read
    # `ingesting` reason (`database_locked`) keeps its own, more specific, meaning.
    data["indexing"] = index_activity(data_dir_path)
    _startup_now = data.get("startup")
    if (
        _db_error is None
        and data["indexing"]["active"]
        and isinstance(_startup_now, dict)
        and _startup_now.get("phase") == "ready"
    ):
        _detail: dict = {"reason": "index_in_progress"}
        if data["indexing"]["lock"] is not None:
            _detail["holder_kind"] = data["indexing"]["lock"]["kind"]
        data["startup"] = {"phase": "ingesting", "detail": _detail}
    # WI-S3-7 (v9.7.0): storage advisory object -- always present, never affects exit code.
    data["storage"] = build_storage_status(cfg, store)
    # SEC-CORTEX-ACCESS-009 (v9.7.1): backup info
    data["backup_info"] = get_backup_info(data_dir_path)
    # ISS-HOOKNOPYFOUND-9.13.0-001 (v9.13.0): last auto-index-hook outcome.
    # Purely advisory -- like `storage` above, it NEVER affects `ok`, `stale`,
    # or any exit code. It exists so a hook that has quietly stopped indexing
    # is visible at the one place a user is told to look.
    data["index_hook"] = index_hook_health(data_dir_path)
    # Remediation round 3 (Megumi NEWID-E / SEC-DATADIRGUARD-9.13.0-P3-006):
    # G3 backup-mirror health -- resolved best-effort (fail-soft: a mirror
    # resolution failure must never block `brain status` itself, matching
    # every other advisory field in this function). Purely advisory, like
    # `storage`/`index_hook` above -- never affects `ok`/`stale`/exit code.
    #
    # AMD10-55 batch 3 (SEC-DATADIRGUARD-9.13.0-P3-007, Megumi re-review
    # NEWID-F): this join now delegates to the ONE shared
    # paths.resolve_mirror_install_dir() helper rather than an independent
    # inline copy -- see that function's own docstring for why three
    # independent copies of this exact join produced SEC-DATADIRGUARD-
    # 9.13.0-P1-006.
    try:
        _mirror_dir = _paths.resolve_mirror_install_dir(repo, cfg, data_dir_path)
    except Exception:
        _mirror_dir = None
    data["mirror_info"] = get_mirror_info(_mirror_dir)
    data["mirror_health"] = mirror_health(data["backup_info"], data["mirror_info"])
    # AMD10-55b4 (G8 reporting half, SEC-KEYESCROW-9.13.0-P2-001): key-escrow
    # verification advisory -- same "print only on a warning" discipline as
    # mirror_health/index_hook above. NEVER affects ok/stale/exit code.
    # Resolved best-effort (fail-soft): a resolution failure must never block
    # `brain status` itself. `crypto.escrow_status()` itself never touches
    # the keyring or requires a resolved key, so this is safe even on a
    # LOCKED install.
    try:
        from . import crypto as _crypto_escrow
        data["escrow_status"] = _crypto_escrow.escrow_status(data_dir_path, cfg)
    except Exception:
        data["escrow_status"] = {"escrow_status": "unverified", "reason": "escrow-status check failed"}
    # SEC-CORTEX-ACCESS-010 (v9.7.1): availability_status
    # When a DB error occurred above, mark unavailable directly.
    if _db_error is not None:
        data["availability_status"] = "unavailable"
    else:
        data["availability_status"] = compute_availability_status(data_dir_path)
    # PLAN-CORTEX-ENC-001 (v9.8.0, Task 10): encryption_status + posture advisory
    # SEC-CORTEX-ENC-007: use the store's actual keyed state to derive encryption_status.
    # - disabled: encryption.enabled is false
    # - unlocked: key resolved AND DB opened successfully
    # - locked:   key unavailable (handled before build_status() by brain.py
    #             main()'s fast-path)
    # - error:    key resolved but DB could not be opened (wrong key / corrupted DB)
    _enc_cfg = cfg.get("encryption", {})
    if not _enc_cfg.get("enabled"):
        encryption_status = "disabled"
    else:
        # The store was built with a resolved key (or we wouldn't reach build_status()).
        # If a DB error occurred despite the key being wired, report as unavailable.
        if _db_error is not None:
            encryption_status = "unlocked"  # key resolved, but DB is unreadable
            data["availability_status"] = "unavailable"
        else:
            encryption_status = "unlocked"
    data["encryption_status"] = encryption_status
    # AMD10-102b1: the cheap form also skips the OS disk-encryption probe (X5: 5.1 of the 6.6 s a fresh
    # cheap call took); the full form is unchanged.
    # AMD10-145 (ISS-STATUSESTIMATEWALK-9.13.0-001): `posture_probe=False` skips the probe on its own, so the
    # advisory freshness walk can read `changed_sources` without the 5 s probe; default True is unchanged.
    data["posture"] = (
        _posture_advisory(data_dir_path)
        if (freshness and posture_probe)
        else _posture_advisory(data_dir_path, probe_disk=False)
    )
    # ISS-REPAIRPERMSREACH-9.13.0-001 (status-check half): control and launcher dirs, both status forms.
    data["permissions"] = permissions_health(data_dir_path)
    # Locked key means the DB cannot be opened -- treat as unavailable.
    # NOTE (behavior-preserving, UI-01b): encryption_status can only be "disabled"
    # or "unlocked" at this point in this function -- the "locked" case is fully
    # handled by brain.py main()'s fast-path before build_status() is ever
    # reached. This branch was dead in the original `_status()` too; kept
    # verbatim (not removed) to preserve exact original behavior during
    # relocation, per this tranche's scope discipline (relocate, don't fix).
    if encryption_status == "locked":
        data["availability_status"] = "unavailable"
    return data
