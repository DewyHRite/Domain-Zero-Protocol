#!/usr/bin/env bash
# G5 -- Harness delete guard POSIX dispatcher (AMD10-55 batch 3,
# ISS-LIVEDATADIRDELETE-9.13.0-001). Reuses lib/python-probe.sh (the same
# PEP-394-safe python3-first probe every other POSIX wrapper in this repo
# uses) to find an interpreter, then runs dzp_delete_guard.py, forwarding
# stdin (the PreToolUse JSON payload) and this process's own exit code
# unchanged.
#
# FAIL-OPEN ON MISSING INTERPRETER (disclosed limitation, documented in
# docs/guides/CORTEX_DATA_SAFETY.md): if no interpreter can be found, this
# dispatcher prints a warning to stderr and exits 0 (ALLOW) rather than
# blocking every single Bash command in the session. The G5 tripwire is
# defense-in-depth on top of G1-G4's own in-process guards, which do not
# depend on this hook at all.
set +e
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib/python-probe.sh
if [ -f "$SCRIPT_DIR/../lib/python-probe.sh" ]; then
  . "$SCRIPT_DIR/../lib/python-probe.sh"
  dzp_python_probe
fi

if [ -z "${DZP_PYTHON:-}" ]; then
  echo "DZP delete guard (G5): no python3/python interpreter found -- ALLOWING this command (fail-open, disclosed limitation; see docs/guides/CORTEX_DATA_SAFETY.md). Set DZP_PYTHON_EXE to fix." >&2
  exit 0
fi

exec "$DZP_PYTHON" "$SCRIPT_DIR/dzp_delete_guard.py"
