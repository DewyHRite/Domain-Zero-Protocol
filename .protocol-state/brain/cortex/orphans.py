"""BUG-CORTEX-PROLIF — orphan install-dir classifier.

``classify_orphans(data_root, current_install_id)``
  Yields one dict per candidate dir under *data_root* (direct children only).

Safety invariants enforced here (referenced by tests):
  INV-2  ``*-shared`` dirs (contain '-shared' or match a known-shared pattern) —
         conservatively: any dir whose name is NOT a pure 12-hex hash is SKIPPED.
         (Non-hash dirs include shared labels like ``<project>-shared``, e.g. ``acme-shared``.)
  INV-3  The *current_install_id* dir is SKIPPED.
  INV-4  A hash dir whose ``brain.db`` is >= ORPHAN_DB_THRESHOLD_BYTES OR has > 0
         rows in ``content_refs`` is NOT an orphan.
  INV-5  A hash dir whose ``brain.db`` ``cortex_installs`` ledger has ANY entry
         (regardless of install_id) other than only the dir's own name is SKIPPED
         as a potential foreign/shared brain.  Actually: if the ledger is non-empty
         AND the sole install_id listed is NOT this dir's own name, it's foreign.
         The conservative rule: if ANY ledger row exists, we check:
           - if there's exactly one row and its install_id == dir_name → still might
             be a stub left behind (OK to delete).
           - if any row has install_id != dir_name → foreign, skip.
  INV-6  Only 12-hex-char dirs (``^[0-9a-f]{12}$``) are inspected.
  INV-7  If brain.db exists but cannot be opened/queried → treat as NON-orphan
         (fail-safe: do NOT delete what we cannot inspect).

``classify_orphans`` remains side-effect-free: it never deletes anything, only
classifies. ``reset_orphans`` (UI-01a, v9.13.0 — relocated here from brain.py's
CLI layer, which retains a thin render-only wrapper of the same name) DOES
perform the actual quarantine/delete file operations; it returns a typed
``ResetOrphansResult`` describing what happened and contains zero print/
sys.exit/argparse/sys.argv of its own — rendering stays in brain.py's
``_reset_orphans`` wrapper per the UI-01a brief's compute-vs-render ruling.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import stat
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Public constants
# ---------------------------------------------------------------------------

#: Regex that matches the 12-hex install-id format produced by paths.install_id().
HASH_DIR_RE = re.compile(r"^[0-9a-f]{12}$")

#: Conservative "stub" threshold: brain.db files below this size are inspected
#: further (content row check). Files at or above this size are treated as having
#: real data (INV-4 fast path).
ORPHAN_DB_THRESHOLD_BYTES: int = 512 * 1024  # 512 KB


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _dir_size_bytes(d: Path) -> int:
    """Sum of all file sizes under *d*, excluding model-cache and symlink targets.

    Uses lstat() to avoid following symlinks.
    """
    import stat as _stat
    total = 0
    try:
        for child in d.rglob("*"):
            if child.name == "model-cache" or "model-cache" in child.parts:
                continue
            try:
                st = child.lstat()
                if _stat.S_ISREG(st.st_mode):
                    total += st.st_size
            except OSError:
                pass
    except OSError:
        pass
    return total


def _latest_mtime(d: Path) -> float | None:
    """Return latest mtime under *d*, excluding model-cache; None means unreadable."""
    latest: float | None = None
    try:
        paths = [d, *list(d.rglob("*"))]
    except OSError:
        return None
    for child in paths:
        if child.name == "model-cache" or "model-cache" in child.parts:
            continue
        try:
            st = child.lstat()
        except OSError:
            return None
        latest = st.st_mtime if latest is None else max(latest, st.st_mtime)
    return latest


def _has_nonempty_memories(d: Path) -> tuple[bool, str]:
    """Return True when a memories/ subtree contains any file or cannot be read."""
    memories = d / "memories"
    if not memories.exists():
        return False, ""
    try:
        if not memories.is_dir() or memories.is_symlink():
            return True, "memories path is not a plain directory"
        for child in memories.rglob("*"):
            try:
                st = child.lstat()
            except OSError as exc:
                return True, f"memories unreadable: {exc}"
            import stat as _stat
            if _stat.S_ISREG(st.st_mode):
                return True, "has memories files"
        return False, ""
    except OSError as exc:
        return True, f"memories unreadable: {exc}"


def _is_stub_db(db_path: Path) -> tuple[bool, str]:
    """Return (is_stub, reason) for a brain.db file.

    ``is_stub=True`` means the DB is empty (no content rows), safe to GC.
    ``is_stub=False`` means it has real data or is unreadable (fail-safe).
    ``reason`` is a human-readable explanation.

    INV-7: any exception → (False, 'unreadable: <msg>')
    INV-4: size >= threshold fast path → (False, 'size >= threshold')
    INV-4: content_refs rows > 0 → (False, 'has N content rows')
    """
    if not db_path.exists():
        # No brain.db at all → treat as stub (empty dir)
        return True, "no brain.db"

    # INV-4 fast path: large file → real data, skip inspection
    try:
        size = db_path.stat().st_size
    except OSError as exc:
        return False, f"unreadable: {exc}"

    if size >= ORPHAN_DB_THRESHOLD_BYTES:
        return False, f"size {size} >= threshold {ORPHAN_DB_THRESHOLD_BYTES}"

    # Open and query — INV-7: any exception → non-orphan
    try:
        conn = sqlite3.connect(str(db_path), timeout=1.0)
        try:
            counts: list[str] = []
            for table, label in (
                ("content_refs", "content rows"),
                ("cortex_entities", "entity rows"),
                ("cortex_edges", "edge rows"),
            ):
                has_table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if has_table is None:
                    return False, f"missing {table} table"
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if count > 0:
                    return False, f"has {count} {label}"
                counts.append(f"0 {label}")

            return True, ", ".join(counts)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        # INV-7: unreadable → fail-safe, never delete
        return False, f"unreadable: {exc}"


def _has_foreign_ledger(db_path: Path, dir_name: str) -> tuple[bool, str]:
    """Return (has_foreign, reason).

    INV-5: if cortex_installs has any row whose install_id != dir_name,
    the DB is considered foreign and must not be deleted.

    Returns (True, reason) when the dir is foreign/shared.
    Returns (False, "") when it is safe (ledger empty, or sole entry matches dir_name).

    INV-7 applies here too: on any error → return (True, 'unreadable: ...') to fail-safe.
    """
    if not db_path.exists():
        return False, ""

    try:
        conn = sqlite3.connect(str(db_path), timeout=1.0)
        try:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cortex_installs'"
            ).fetchone()
            if has_table is None:
                return False, ""

            rows = conn.execute(
                "SELECT install_id FROM cortex_installs"
            ).fetchall()

            if not rows:
                return False, ""

            install_ids = [r[0] for r in rows]
            foreign = [iid for iid in install_ids if iid != dir_name]
            if foreign:
                return True, f"foreign ledger entries: {foreign}"
            # Only our own dir_name is in the ledger — still a stub, not foreign
            return False, ""
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        # INV-7: unreadable → fail-safe
        return True, f"unreadable ledger: {exc}"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def classify_orphans(
    data_root: Path,
    current_install_id: str,
    *,
    older_than_days: int = 30,
    protected_dirs: "tuple[Path, ...] | list[Path]" = (),
) -> list[dict]:
    """Classify all candidate dirs under *data_root* and return a list of dicts.

    Only direct children of *data_root* are inspected (no recursion, no symlink
    traversal outside the root).

    Each result dict has:
        name         (str)   directory name
        path         (Path)  full path
        is_orphan    (bool)  True → safe-to-delete orphan candidate
        reason       (str)   human-readable classification reason
        size_bytes   (int)   total byte size of the directory

    Dirs that are protected (shared, current, non-hash) are NOT included in the
    result list at all — only hash-named dirs are returned (is_orphan=True or False).
    """
    results: list[dict] = []
    protected = _protected_keys(protected_dirs)

    try:
        children = list(data_root.iterdir())
    except OSError:
        return results

    for child in children:
        # Only look at directories; skip files (e.g. index.log) and symlinks.
        # Use lstat to avoid following symlinks (symlink to a dir is not traversed).
        try:
            st = child.lstat()
        except OSError:
            continue
        import stat as _stat
        if not _stat.S_ISDIR(st.st_mode):
            continue

        name = child.name

        # INV-6: only 12-hex dirs are classified
        if not HASH_DIR_RE.fullmatch(name):
            continue  # shared labels, misc dirs — not in results at all

        # INV-3: skip current install
        if name == current_install_id:
            continue

        # L10: the ACTIVE directory by its real path/name. The live data dir can come from a data-dir
        # override or DZP_CORTEX_INSTALL_ID, so its folder name need not equal the id the caller derived;
        # without this an empty live store with a 12-hex name classifies as an orphan.
        if _path_key(child) in protected or name in {p.name for p in protected_dirs}:
            continue

        size_bytes = _dir_size_bytes(child)
        db_path = child / "brain.db"

        latest_mtime = _latest_mtime(child)
        if latest_mtime is None:
            results.append({
                "name": name,
                "path": child,
                "is_orphan": False,
                "reason": "mtime unreadable",
                "size_bytes": size_bytes,
            })
            continue
        if older_than_days > 0:
            age_seconds = time.time() - latest_mtime
            min_age_seconds = older_than_days * 86400
            if age_seconds < min_age_seconds:
                results.append({
                    "name": name,
                    "path": child,
                    "is_orphan": False,
                    "reason": f"recently modified (< {older_than_days} days)",
                    "size_bytes": size_bytes,
                })
                continue

        # INV-5: check for foreign ledger entries first (fail-safe: if foreign → not orphan)
        is_foreign, foreign_reason = _has_foreign_ledger(db_path, name)
        if is_foreign:
            results.append({
                "name": name,
                "path": child,
                "is_orphan": False,
                "reason": foreign_reason,
                "size_bytes": size_bytes,
            })
            continue

        has_memories, memories_reason = _has_nonempty_memories(child)
        if has_memories:
            results.append({
                "name": name,
                "path": child,
                "is_orphan": False,
                "reason": memories_reason,
                "size_bytes": size_bytes,
            })
            continue

        if size_bytes >= ORPHAN_DB_THRESHOLD_BYTES:
            results.append({
                "name": name,
                "path": child,
                "is_orphan": False,
                "reason": f"recursive size {size_bytes} >= threshold {ORPHAN_DB_THRESHOLD_BYTES}",
                "size_bytes": size_bytes,
            })
            continue

        # INV-4 + INV-7: stub check
        is_stub, stub_reason = _is_stub_db(db_path)
        results.append({
            "name": name,
            "path": child,
            "is_orphan": is_stub,
            "reason": stub_reason,
            "size_bytes": size_bytes,
        })

    return results


# ---------------------------------------------------------------------------
# reset_orphans() — UI-01a (v9.13.0): compute, relocated from brain.py's
# CLI layer. Performs the actual quarantine/hard-delete file operations;
# returns a typed result. Zero print/sys.exit/argparse/sys.argv here — the
# CLI-side render wrapper (brain.py's `_reset_orphans`) prints the trace.
# ---------------------------------------------------------------------------

@dataclass
class OrphanRmtreeError:
    """One sub-path failure recorded during a hard-delete rmtree() pass."""

    path: str
    error: str


@dataclass
class OrphanAction:
    """The outcome of attempting to reap a single orphan candidate."""

    name: str
    outcome: str  # "quarantined" | "deleted" | "skipped" | "error"
    reason: str = ""
    dest: str | None = None
    error: str | None = None
    rmtree_errors: list[OrphanRmtreeError] = field(default_factory=list)


@dataclass
class ResetOrphansResult:
    """Typed result of a `reset_orphans()` call — compute, no rendering."""

    data_root: Path
    orphans: list[dict]
    non_orphans: list[dict]
    total_reclaimable: int
    dry_run: bool
    hard_delete: bool
    actions: list[OrphanAction]
    action_count: int
    skipped: int
    errors: int
    trash_dir: Path | None

    @property
    def exit_code(self) -> int:
        return 0 if self.errors == 0 else 1


def _is_reparse_point(p: Path) -> bool:
    try:
        st = p.lstat()
    except OSError:
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _path_key(p: Path) -> str:
    try:
        return os.path.normcase(str(p.resolve()))
    except OSError:
        return os.path.normcase(os.path.abspath(str(p)))


def _protected_keys(protected_dirs) -> "set[str]":
    return {_path_key(Path(p)) for p in (protected_dirs or ())}


def _is_plain_child(
    p: Path, *, data_root: Path, current_install_id: str, protected_dirs=(),
) -> tuple[bool, str]:
    try:
        if not p.is_dir() or p.is_symlink():
            return False, "not a plain directory"
        if _is_reparse_point(p):
            return False, "reparse point/junction rejected"
        if not HASH_DIR_RE.fullmatch(p.name):
            return False, "not a 12-hex install dir"
        root_resolved = data_root.resolve()
        current_resolved = (data_root / current_install_id).resolve()
        p_resolved = p.resolve()
        if p.parent.resolve() != root_resolved:
            return False, "not a direct child of data root"
        if p_resolved == root_resolved:
            return False, "target resolves to data root"
        if p_resolved == current_resolved:
            return False, "target resolves to current install"
        if _path_key(p) in _protected_keys(protected_dirs):
            return False, "target resolves to the active data directory"
        if os.path.normcase(os.path.realpath(p)) != os.path.normcase(os.path.abspath(p)):
            return False, "realpath mismatch (possible junction/symlink)"
        return True, ""
    except OSError as exc:
        return False, f"validation failed: {exc}"


def reset_orphans(
    data_root: Path,
    current_install_id: str,
    *,
    execute: bool,
    older_than_days: int = 30,
    hard_delete: bool = False,
    protected_dirs: "tuple[Path, ...] | list[Path]" = (),
) -> ResetOrphansResult:
    """BUG-CORTEX-PROLIF: GC of orphaned install dirs in the Cortex data root.

    UI-01a (v9.13.0): relocated here from brain.py's CLI layer. This is the
    COMPUTE half (classification + the actual quarantine/hard-delete file
    operations); brain.py's `_reset_orphans` wrapper renders the returned
    `ResetOrphansResult` to stdout/stderr and maps `exit_code` to its own
    `int` return, preserving the original CLI contract.

    Dry-run (execute=False, the DEFAULT): classifies candidates only, no
    filesystem mutation — `ResetOrphansResult.dry_run` is True, `actions` is
    empty.

    Execute (execute=True, requires --execute + --yes at the CLI layer):
    quarantines confirmed orphan dirs by default; --hard-delete permanently
    removes them.

    Safety invariants (enforced by classify_orphans + the revalidation and
    plain-child checks below):
      INV-2  *-shared dirs (non-hash names) are NEVER candidates.
      INV-3  The current install dir is NEVER a candidate.
      INV-4  Hash dirs with real data are NOT candidates.
      INV-5  Hash dirs with foreign cortex_installs entries are SKIPPED.
      INV-6  Only 12-hex-char dirs are inspected.
      INV-7  Unreadable brain.db → treated as non-orphan (fail-safe).
    """
    if older_than_days < 0:
        raise ValueError("--older-than-days must be >= 0")

    results = classify_orphans(
        data_root, current_install_id, older_than_days=older_than_days, protected_dirs=protected_dirs
    )
    orphans = [r for r in results if r["is_orphan"]]
    non_orphans = [r for r in results if not r["is_orphan"]]
    total_reclaimable = sum(r["size_bytes"] for r in orphans)

    if not execute:
        return ResetOrphansResult(
            data_root=data_root,
            orphans=orphans,
            non_orphans=non_orphans,
            total_reclaimable=total_reclaimable,
            dry_run=True,
            hard_delete=hard_delete,
            actions=[],
            action_count=0,
            skipped=0,
            errors=0,
            trash_dir=None,
        )

    def _still_orphan(name: str) -> tuple[bool, str]:
        fresh = classify_orphans(
            data_root, current_install_id, older_than_days=older_than_days, protected_dirs=protected_dirs
        )
        for item in fresh:
            if item["name"] == name:
                if item["is_orphan"]:
                    return True, item["reason"]
                return False, item["reason"]
        return False, "candidate disappeared or is no longer classifiable"

    actions: list[OrphanAction] = []
    action_count = 0
    errors = 0
    skipped = 0
    trash_dir: Path | None = None
    if not hard_delete:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        trash_dir = data_root / f".trash-{stamp}"
        suffix = 1
        while trash_dir.exists():
            trash_dir = data_root / f".trash-{stamp}-{suffix}"
            suffix += 1

    # ISS-INSTALLLOCKCOVERAGE-9.13.0-001: each candidate is revalidated and removed (or moved) UNDER its own
    # sibling install lock (`<root>/<segment>.dzp-guard.lock`, the lock `paths.data_dir()` takes), so another
    # process opening that install cannot interleave with the delete; revalidating OUTSIDE the lock is what left
    # the window. One lock per candidate, never one held across several. A candidate whose lock cannot be taken
    # is SKIPPED: for a remover the safe direction is not deleting. Residuals: ISS-INSTALLLOCKLATE-9.13.0-001,
    # ISS-MACOSMIGRATELOCK-9.13.0-001.
    from . import install_lock as _install_lock

    for r in orphans:
        dirpath: Path = r["path"]
        with _install_lock.acquire_install_guard_lock(
            dirpath, lock_file=_install_lock.sibling_lock_path(dirpath)
        ) as _locked:
            if not _locked:
                actions.append(OrphanAction(
                    name=r["name"], outcome="skipped", reason="install guard lock not acquired",
                ))
                skipped += 1
                continue

            ok, reason = _still_orphan(r["name"])
            if not ok:
                actions.append(OrphanAction(
                    name=r["name"], outcome="skipped", reason=f"revalidation failed: {reason}",
                ))
                skipped += 1
                continue

            ok, reason = _is_plain_child(
                dirpath, data_root=data_root, current_install_id=current_install_id, protected_dirs=protected_dirs
            )
            if not ok:
                actions.append(OrphanAction(name=r["name"], outcome="skipped", reason=reason))
                skipped += 1
                continue

            try:
                if hard_delete:
                    rmtree_errors: list[OrphanRmtreeError] = []

                    def _record_rmtree_error(function, path, exc_info, _errs=rmtree_errors) -> None:
                        _errs.append(OrphanRmtreeError(path=str(path), error=str(exc_info[1])))

                    shutil.rmtree(str(dirpath), onerror=_record_rmtree_error)
                    if rmtree_errors:
                        errors += len(rmtree_errors)
                        actions.append(OrphanAction(
                            name=r["name"], outcome="error", rmtree_errors=rmtree_errors,
                        ))
                        continue
                    actions.append(OrphanAction(name=r["name"], outcome="deleted"))
                else:
                    assert trash_dir is not None
                    trash_dir.mkdir(parents=True, exist_ok=True)
                    dest = trash_dir / r["name"]
                    if dest.exists():
                        actions.append(OrphanAction(
                            name=r["name"], outcome="skipped", reason="quarantine destination exists",
                        ))
                        skipped += 1
                        continue
                    shutil.move(str(dirpath), str(dest))
                    actions.append(OrphanAction(name=r["name"], outcome="quarantined", dest=str(dest)))
                action_count += 1
            except OSError as exc:
                verb = "deleting" if hard_delete else "quarantining"
                actions.append(OrphanAction(name=r["name"], outcome="error", error=f"{verb}: {exc}"))
                errors += 1

    return ResetOrphansResult(
        data_root=data_root,
        orphans=orphans,
        non_orphans=non_orphans,
        total_reclaimable=total_reclaimable,
        dry_run=False,
        hard_delete=hard_delete,
        actions=actions,
        action_count=action_count,
        skipped=skipped,
        errors=errors,
        trash_dir=trash_dir,
    )
