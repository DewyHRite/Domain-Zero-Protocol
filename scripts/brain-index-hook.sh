#!/usr/bin/env bash
set +e
# CODE-001 (Toji audit 2026-08-03, v9.12.0 Wave B1): resolve python3-first
# (PEP 394-safe) rather than bare `python`. This hook is fail-soft by design
# (never blocks session end -- see the header comment at the end of this
# file), so an absent interpreter degrades to the SAME "skip, don't block"
# behavior it already had: DZP_PYTHON stays empty, the python-dependent
# steps below are skipped rather than attempted with an empty command.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib/python-probe.sh
if [ -f "$SCRIPT_DIR/lib/python-probe.sh" ]; then
  . "$SCRIPT_DIR/lib/python-probe.sh"
  dzp_python_probe
fi
repo="$(git rev-parse --show-toplevel 2>/dev/null)"
# ISS-NESTEDINSTALLROOT-9.13.1-P2-001: a DZP install can sit in a folder of another git repository, where git's top level
# is the outer project. When this script and the current folder share one git top level, use the install that holds it.
# `cd` instead of `git -C`: Git Bash does not convert a path that contains an apostrophe for a Windows program.
own_prefix="$(cd "$SCRIPT_DIR/.." 2>/dev/null && git rev-parse --show-prefix 2>/dev/null || true)"
own_top="$(cd "$SCRIPT_DIR/.." 2>/dev/null && git rev-parse --show-toplevel 2>/dev/null || true)"
if [ -n "$own_prefix" ] && [ "$own_top" = "$repo" ] && [ -f "$repo/${own_prefix}.protocol-state/brain/brain.py" ]; then
  repo="$repo/${own_prefix%/}"
fi
log_root="${LOCALAPPDATA:-$HOME/.local/share}/dzp-cortex"
if [ -n "$repo" ] && [ -n "${DZP_PYTHON:-}" ]; then
  # B6: pass $repo as a DATA argument (sys.argv[1]) rather than interpolating
  # it into the Python source string.  Interpolation breaks on paths that
  # contain apostrophes and can alter the snippet being executed.
  data_dir="$("$DZP_PYTHON" -c 'import sys; from pathlib import Path; repo=Path(sys.argv[1]).resolve(); sys.path.insert(0, str(repo/".protocol-state"/"brain")); from cortex import config, paths; cfg=config.load(repo); print(paths.data_dir(repo, cfg))' "$repo" 2>/dev/null)"
  if [ -n "$data_dir" ]; then
    log_root="$data_dir"
  fi
fi
mkdir -p "$log_root" 2>/dev/null
# ISS-HOOKNOENFORCE-9.13.0-P2-001 (2026-09-15, mirroring the PowerShell hook's
# identical fix for parity): index.lock is no longer created, reaped, or
# removed by THIS script. Lock ownership moved into brain.py itself
# (cortex/index_lock.py, opted into via --own-lock below), so cleanup runs
# inside the SAME process that does the indexing -- independent of whether
# THIS hook's own shell process survives long enough to reach its `timeout`
# wait or the EXIT trap that used to own the lock file. The staleness
# contract (900 s) is unchanged; it now lives in
# cortex.index_lock.STALE_SECONDS (reused from cortex.recover
# .clear_stale_lock's existing default -- one shared constant).
#
# ISS-HOOKNOENFORCE-9.13.0-P2-001: log the launch attempt BEFORE the
# indexer actually starts, so evidence of it exists even if this shell
# process is killed at the worst possible moment.
#
# ISS-HOOKTIMEOUTSHORT-9.13.0-001 (2026-09-16): this hook had the SAME 30s
# ceiling as its PowerShell sibling, and therefore the same defect -- a real
# incremental index of this repository was measured at ~37s, so `timeout 30`
# killed a healthy indexer on an ordinary run. Raised to the same 900s default
# (cortex.index_lock.STALE_SECONDS: a run past the staleness contract is one
# the rest of the system already considers dead) and made overridable by the
# same env var the PowerShell hook uses, so the two hosts share one knob.
#
# Disclosed asymmetry, not an oversight: the PowerShell hook ALSO gained an
# idle/no-progress watchdog, which is what makes a long ceiling safe there.
# `timeout(1)` has no idle mode, and building a progress watchdog out of a
# background poller in POSIX sh would add a second process and a kill path to
# a hook whose entire contract is "fail soft, never block session end". POSIX
# gets the corrected ceiling only. The residual exposure is narrower here than
# it was on Windows: this hook redirects the child's stderr to a FILE
# (`2>>"$log_root/index.log"`), which is exactly why it never had
# BUG-HOOKSTDERRDEATH-9.13.0-001, and `timeout` remains attached to the child
# even if this shell is killed.
DZP_INDEX_HOOK_TIMEOUT="${DZP_INDEX_HOOK_TIMEOUT_SECONDS:-900}"
case "$DZP_INDEX_HOOK_TIMEOUT" in
  ''|*[!0-9]*|0) DZP_INDEX_HOOK_TIMEOUT=900 ;;
esac
if [ -n "$repo" ] && [ -n "${DZP_PYTHON:-}" ]; then
  printf '%s %s\n' "$(date -Iseconds 2>/dev/null)" "index hook: launching indexer (own-lock)" >>"$log_root/index.log" 2>/dev/null
  # AMD10-122 (ISS-INDEXADMISSION-9.13.0-001): the CLI child is the admission boundary. Profile
  # `hook` = ONE resource-gate measurement, no wait (this hook must never block session end). A
  # refusal exits 75. Until now this hook recorded NOTHING about a failing child (stdout is
  # discarded, stderr only appended), so a refusal, a crash or a `timeout` kill (124) was silent in
  # `brain status`; it now logs "index hook exited with code N" for a nonzero code, the same wording
  # the PowerShell sibling already writes, which cortex/health.py classifies as a warning.
  if command -v timeout >/dev/null 2>&1; then
    timeout "$DZP_INDEX_HOOK_TIMEOUT" "$DZP_PYTHON" "$repo/.protocol-state/brain/brain.py" --repo "$repo" index --incremental --own-lock --admission-profile hook >/dev/null 2>>"$log_root/index.log"
    dzp_index_rc=$?
  else
    "$DZP_PYTHON" "$repo/.protocol-state/brain/brain.py" --repo "$repo" index --incremental --own-lock --admission-profile hook >/dev/null 2>>"$log_root/index.log"
    dzp_index_rc=$?
  fi
  if [ "$dzp_index_rc" -ne 0 ]; then
    printf '%s %s\n' "$(date -Iseconds 2>/dev/null)" "index hook exited with code $dzp_index_rc" >>"$log_root/index.log" 2>/dev/null
  fi
elif [ -n "$repo" ]; then
  printf '%s %s\n' "$(date -Iseconds 2>/dev/null)" "index hook skipped; no python3/python interpreter found on PATH" >>"$log_root/index.log" 2>/dev/null
fi
exit 0
