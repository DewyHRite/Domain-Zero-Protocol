#!/bin/sh
# Domain Zero Protocol - Git Hook Installer (FEAT-GUARD-001, v9.13.1)
#
# Installs the DZP unified pre-commit hook (publish-branch skip + append-only
# guard + agent/protected-file guard + protocol validation). Git cannot
# auto-install hooks from a clone, so this opt-in installer is part of setup.
#
# Usage:  sh scripts/install-git-hooks.sh   [--uninstall]
set -eu

ROOT=$(git rev-parse --show-toplevel 2>/dev/null || pwd)
HOOKS_DIR=$(git rev-parse --git-path hooks 2>/dev/null || echo "$ROOT/.git/hooks")
SRC="$ROOT/scripts/git-hooks/pre-commit"
DEST="$HOOKS_DIR/pre-commit"

# Match either the new unified hook header or the legacy FEAT-REQ-001 header.
_is_dzp_hook() {
    grep -qE "Domain Zero Protocol - (Unified Pre-commit Hook|Agent / Protected-File Commit Guard)" "$1" 2>/dev/null
}

_is_dzp_push_guard() {
    grep -q "Domain Zero Protocol - Public-Remote Push Guard" "$1" 2>/dev/null
}

_is_dzp_commitmsg_guard() {
    grep -q "Domain Zero Protocol - Commit-Message Result-Trace Guard" "$1" 2>/dev/null
}

if [ "${1:-}" = "--uninstall" ]; then
    if [ -f "$DEST" ] && _is_dzp_hook "$DEST"; then
        rm -f "$DEST"
        echo "[OK] Removed DZP pre-commit hook: $DEST"
    else
        echo "[--] No DZP pre-commit hook found at: $DEST"
    fi
    if [ -f "$HOOKS_DIR/pre-push" ] && _is_dzp_push_guard "$HOOKS_DIR/pre-push"; then
        rm -f "$HOOKS_DIR/pre-push"
        echo "[OK] Removed DZP public-remote push guard: $HOOKS_DIR/pre-push"
    fi
    if [ -f "$HOOKS_DIR/commit-msg" ] && _is_dzp_commitmsg_guard "$HOOKS_DIR/commit-msg"; then
        rm -f "$HOOKS_DIR/commit-msg"
        echo "[OK] Removed DZP commit-message result-trace guard: $HOOKS_DIR/commit-msg"
    fi
    exit 0
fi

if [ ! -f "$SRC" ]; then
    echo "[ERROR] Hook source not found: $SRC" >&2
    exit 1
fi

mkdir -p "$HOOKS_DIR"

if [ -f "$DEST" ] && ! _is_dzp_hook "$DEST"; then
    backup="$DEST.dzp-backup.$(date +%Y%m%d_%H%M%S)"
    cp "$DEST" "$backup"
    echo "[!] Existing pre-commit hook backed up to: $backup"
fi

# Pre-push public-remote guard (ISS-ISOLATION-9.13.0-001) -- maintainer-only
# source, deliberately absent from published distributions. Per the standing
# coverage rule, the skip is announced, never silent.
PUSH_SRC="$ROOT/scripts/git-hooks/pre-push"
PUSH_DEST="$HOOKS_DIR/pre-push"
if [ -f "$PUSH_SRC" ]; then
    if [ -f "$PUSH_DEST" ] && ! _is_dzp_push_guard "$PUSH_DEST"; then
        backup="$PUSH_DEST.dzp-backup.$(date +%Y%m%d_%H%M%S)"
        cp "$PUSH_DEST" "$backup"
        echo "[!] Existing pre-push hook backed up to: $backup"
    fi
    cp "$PUSH_SRC" "$PUSH_DEST"
    chmod +x "$PUSH_DEST" 2>/dev/null || true
    echo "[OK] Installed DZP public-remote push guard: $PUSH_DEST"
else
    echo "[--] Pre-push guard source not present (maintainer-only; expected in consumer installs) - SKIPPED, push-remote enforcement NOT active."
fi

# Commit-msg result-trace guard (ISS-COMMITMSGRESULT-9.13.0-001) -- maintainer-only
# source, deliberately absent from published distributions (it traces quoted test
# results to scripts/measure_run.py logs, itself dev-only). The skip is announced,
# never silent. Re-running this installer upgrades an existing install.
CM_SRC="$ROOT/scripts/git-hooks/commit-msg"
CM_DEST="$HOOKS_DIR/commit-msg"
if [ -f "$CM_SRC" ]; then
    if [ -f "$CM_DEST" ] && ! _is_dzp_commitmsg_guard "$CM_DEST"; then
        backup="$CM_DEST.dzp-backup.$(date +%Y%m%d_%H%M%S)"
        cp "$CM_DEST" "$backup"
        echo "[!] Existing commit-msg hook backed up to: $backup"
    fi
    cp "$CM_SRC" "$CM_DEST"
    chmod +x "$CM_DEST" 2>/dev/null || true
    echo "[OK] Installed DZP commit-message result-trace guard: $CM_DEST"
    echo "    Quoted test summary lines must carry 'Measured-by: <measure_run log>' (or 'Relayed from <source>:')."
    echo "    Break-glass for one commit: DZP_ALLOW_UNTRACED_RESULT=1 git commit ..."
else
    echo "[--] Commit-msg guard source not present (maintainer-only; expected in consumer installs) - SKIPPED, commit-message result tracing NOT active."
fi

cp "$SRC" "$DEST"
chmod +x "$DEST" 2>/dev/null || true
echo "[OK] Installed DZP unified pre-commit hook: $DEST"
echo "    Guards: publish-branch skip, append-only docs, protected paths,"
echo "    and protocol state validation."
echo "    Protects: protocol/, .claude/agents/, protocol.config.yaml, and other"
echo "    custom_agent_security.file_protection.immutable_paths entries."
echo "    Override a single commit with: git commit --no-verify"

# ISS-IDGOVDEFAULT-9.13.0-001: this is the documented re-run/upgrade home for
# the issue-ID governance bootstrap (D153/D154/D155) -- best-effort, LOUD,
# never blocks or fails hook installation. Backfills legacy citations then
# flips issue_governance.enabled -> true, unless opt_out: true is set. Safe
# to run every time (idempotent no-op once already enabled/opted-out).
BOOTSTRAP="$ROOT/scripts/idgov/bootstrap.py"
if [ -f "$BOOTSTRAP" ]; then
    PYTHON_BIN=""
    for cand in python3 python; do
        if command -v "$cand" >/dev/null 2>&1; then
            PYTHON_BIN="$cand"
            break
        fi
    done
    if [ -n "$PYTHON_BIN" ]; then
        "$PYTHON_BIN" "$BOOTSTRAP" --repo-root "$ROOT" || \
            echo "[!] idgov bootstrap did not complete cleanly (non-fatal, hook install still succeeded)." >&2
    else
        echo "[--] No python3/python found on PATH -- skipped issue-ID governance bootstrap (non-fatal)." >&2
    fi
else
    echo "[--] idgov bootstrap script not present -- skipped (expected on pre-v9.13.0 installs)." >&2
fi
