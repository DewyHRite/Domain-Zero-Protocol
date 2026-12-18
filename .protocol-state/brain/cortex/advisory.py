"""cortex.advisory -- in-process suspension of ADVISORY writes while the store
gate holds a COPY or REPLACE (AMD10-102a1, ISS-BACKUPADVISORYSTALL-9.13.0-001,
Maki 102a1 item 1, Megumi condition 8).

WHY. A snapshot backup holds a SHARED lock on brain.db for as long as it reads
(single step, spike A). A writer in another connection cannot commit until that
ends, so each of these three writes would wait out the 10 s busy timeout and then
fail, on the READ path of a query:
  * the query-cache insert (`retrieval.store_cache`),
  * the recall stamp (`Store._update_last_recalled_at`, LRU opt-in),
  * the first-use install stamp (`Store._stamp_install_soft`).
All three are advisory (a cache, a timestamp, a best-effort heartbeat); skipping
one costs nothing, and the snapshot is already consistent without excluding them.

DERIVED, NOT TOGGLED. `suspended()` asks a probe bound by the Cortex UI service
(`StoreGate.advisory_suspended`, true exactly while a COPY or REPLACE holder
exists, or while a UI restore is between admission and the end of its worker --
`StoreGate.restore_window`, AMD10-102a1 round 14: a restore stages and verifies
with no gate held, and /health's install stamp stalled behind the staged copy's
fsync). There is no `suspend()`/`resume()` pair that a missed resume could leave
stuck, which would silently disable recall tracking and the query cache.

The restore window is a counter that only a `finally` decrements, so a restore that
is REFUSED or CRASHES always lifts it. One case it cannot cover: a restore worker
that never returns at all (a hung fsync, a wedged volume) never reaches its
`finally`, so suspension stays on for as long as that worker is stuck. That is the
intended direction (a stuck restore is no time to stamp the live store) and it is
visible: `StoreGate.snapshot()["restore_windows"]` shows the open spans
(AMD10-142, ISS-RESTOREWINDOWTIDY-9.13.0-001).

SCOPE. In-process only. The CLI is a separate process that never binds a probe
and keeps its behaviour; a cross-process query during a backup keeps the stall
(stated residual). With no probe bound, `suspended()` is False.
"""
from __future__ import annotations

import threading
from typing import Callable, Optional

_lock = threading.Lock()
_probe: "Optional[Callable[[], bool]]" = None
_skipped: "dict[str, int]" = {}


def bind(probe: "Callable[[], bool]") -> None:
    """Registers the in-process suspension probe (the last binding wins)."""
    global _probe
    with _lock:
        _probe = probe


def unbind(probe: "Callable[[], bool] | None" = None) -> None:
    """Removes the probe; with an argument, only if it is still the bound one."""
    global _probe
    with _lock:
        if probe is None or _probe is probe:
            _probe = None


def suspended() -> bool:
    """A cheap flag read. A probe that raises counts as NOT suspended (an
    advisory write is then merely attempted, as it always was)."""
    probe = _probe
    if probe is None:
        return False
    try:
        return bool(probe())
    except Exception:  # noqa: BLE001 - never let the probe break a query
        return False


def note_skip(kind: str) -> None:
    with _lock:
        _skipped[kind] = _skipped.get(kind, 0) + 1


def skipped_count(kind: "str | None" = None) -> int:
    with _lock:
        if kind is None:
            return sum(_skipped.values())
        return _skipped.get(kind, 0)


def reset_counts() -> None:
    with _lock:
        _skipped.clear()
