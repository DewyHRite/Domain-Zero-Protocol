#!/usr/bin/env bash
set -euo pipefail
# CODE-001 (Toji audit 2026-08-03, v9.12.0 Wave B1): resolve python3-first
# (PEP 394-safe) rather than invoking bare `python`. Sourced relative to
# THIS SCRIPT's own location, not cwd, so it behaves the same regardless of
# where it's invoked from -- see scripts/lib/python-probe.sh.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib/python-probe.sh
. "$SCRIPT_DIR/lib/python-probe.sh"
if ! dzp_python_probe; then
    echo "brain.sh: no python3/python interpreter found on PATH" >&2
    exit 1
fi
repo="$(git rev-parse --show-toplevel)"
# ISS-NESTEDINSTALLROOT-9.13.1-P2-001: a DZP install can sit in a folder of another git repository, where git's top level
# is the outer project. When this script and the current folder share one git top level, use the install that holds it.
# `cd` instead of `git -C`: Git Bash does not convert a path that contains an apostrophe for a Windows program.
own_prefix="$(cd "$SCRIPT_DIR/.." 2>/dev/null && git rev-parse --show-prefix 2>/dev/null || true)"
own_top="$(cd "$SCRIPT_DIR/.." 2>/dev/null && git rev-parse --show-toplevel 2>/dev/null || true)"
if [ -n "$own_prefix" ] && [ "$own_top" = "$repo" ] && [ -f "$repo/${own_prefix}.protocol-state/brain/brain.py" ]; then
  repo="$repo/${own_prefix%/}"
fi
"$DZP_PYTHON" "$repo/.protocol-state/brain/brain.py" --repo "$repo" "$@"
