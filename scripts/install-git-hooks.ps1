# Domain Zero Protocol - Git Hook Installer (FEAT-GUARD-001, v9.13.0)
#
# Installs the DZP unified pre-commit hook (publish-branch skip + append-only
# guard + agent/protected-file guard + protocol validation). Git cannot
# auto-install hooks from a clone, so this opt-in installer is part of setup.
#
# Usage:  pwsh scripts/install-git-hooks.ps1   [-Uninstall]
[CmdletBinding()]
param([switch]$Uninstall)
$ErrorActionPreference = 'Stop'

$root = (& git rev-parse --show-toplevel 2>$null)
if (-not $root) { $root = (Get-Location).Path }
$hooksDir = (& git rev-parse --git-path hooks 2>$null)
if (-not $hooksDir) { $hooksDir = Join-Path $root '.git/hooks' }
if (-not [System.IO.Path]::IsPathRooted($hooksDir)) { $hooksDir = Join-Path $root $hooksDir }

$src  = Join-Path $root 'scripts/git-hooks/pre-commit'
$dest = Join-Path $hooksDir 'pre-commit'

# Match either the new unified hook header or the legacy FEAT-REQ-001 header.
function Test-IsDzpHook($path) {
    if (-not (Test-Path $path)) { return $false }
    $content = Get-Content $path -Raw -ErrorAction SilentlyContinue
    return $content -match 'Domain Zero Protocol - (Unified Pre-commit Hook|Agent / Protected-File Commit Guard)'
}

function Test-IsDzpPushGuard($path) {
    if (-not (Test-Path $path)) { return $false }
    $content = Get-Content $path -Raw -ErrorAction SilentlyContinue
    return $content -match 'Domain Zero Protocol - Public-Remote Push Guard'
}

function Test-IsDzpCommitMsgGuard($path) {
    if (-not (Test-Path $path)) { return $false }
    $content = Get-Content $path -Raw -ErrorAction SilentlyContinue
    return $content -match 'Domain Zero Protocol - Commit-Message Result-Trace Guard'
}

if ($Uninstall) {
    if (Test-IsDzpHook $dest) {
        Remove-Item $dest -Force
        Write-Host "[OK] Removed DZP pre-commit hook: $dest"
    } else {
        Write-Host "[--] No DZP pre-commit hook found at: $dest"
    }
    $pushDest = Join-Path $hooksDir 'pre-push'
    if (Test-IsDzpPushGuard $pushDest) {
        Remove-Item $pushDest -Force
        Write-Host "[OK] Removed DZP public-remote push guard: $pushDest"
    }
    $cmDestU = Join-Path $hooksDir 'commit-msg'
    if (Test-IsDzpCommitMsgGuard $cmDestU) {
        Remove-Item $cmDestU -Force
        Write-Host "[OK] Removed DZP commit-message result-trace guard: $cmDestU"
    }
    exit 0
}

if (-not (Test-Path $src)) { Write-Error "Hook source not found: $src"; exit 1 }
if (-not (Test-Path $hooksDir)) { New-Item -ItemType Directory -Force -Path $hooksDir | Out-Null }

if ((Test-Path $dest) -and -not (Test-IsDzpHook $dest)) {
    $backup = "$dest.dzp-backup.$(Get-Date -Format yyyyMMdd_HHmmss)"
    Copy-Item $dest $backup -Force
    Write-Host "[!] Existing pre-commit hook backed up to: $backup"
}

# Pre-push public-remote guard (ISS-ISOLATION-9.13.0-001) -- maintainer-only
# source, deliberately absent from published distributions. Per the standing
# coverage rule, the skip is announced, never silent.
$pushSrc  = Join-Path $root 'scripts/git-hooks/pre-push'
$pushDest = Join-Path $hooksDir 'pre-push'
if (Test-Path $pushSrc) {
    if ((Test-Path $pushDest) -and -not (Test-IsDzpPushGuard $pushDest)) {
        $pushBackup = "$pushDest.dzp-backup.$(Get-Date -Format yyyyMMdd_HHmmss)"
        Copy-Item $pushDest $pushBackup -Force
        Write-Host "[!] Existing pre-push hook backed up to: $pushBackup"
    }
    Copy-Item $pushSrc $pushDest -Force
    Write-Host "[OK] Installed DZP public-remote push guard: $pushDest"
} else {
    Write-Host "[--] Pre-push guard source not present (maintainer-only; expected in consumer installs) - SKIPPED, push-remote enforcement NOT active."
}

# Commit-msg result-trace guard (ISS-COMMITMSGRESULT-9.13.0-001) -- maintainer-only
# source, deliberately absent from published distributions (it traces quoted test
# results to scripts/measure_run.py logs, itself dev-only). The skip is announced,
# never silent. Re-running this installer upgrades an existing install.
$cmSrc  = Join-Path $root 'scripts/git-hooks/commit-msg'
$cmDest = Join-Path $hooksDir 'commit-msg'
if (Test-Path $cmSrc) {
    if ((Test-Path $cmDest) -and -not (Test-IsDzpCommitMsgGuard $cmDest)) {
        $cmBackup = "$cmDest.dzp-backup.$(Get-Date -Format yyyyMMdd_HHmmss)"
        Copy-Item $cmDest $cmBackup -Force
        Write-Host "[!] Existing commit-msg hook backed up to: $cmBackup"
    }
    Copy-Item $cmSrc $cmDest -Force
    Write-Host "[OK] Installed DZP commit-message result-trace guard: $cmDest"
    Write-Host "    Quoted test summary lines must carry 'Measured-by: <measure_run log>' (or 'Relayed from <source>:')."
    Write-Host "    Break-glass for one commit: DZP_ALLOW_UNTRACED_RESULT=1 git commit ..."
} else {
    Write-Host "[--] Commit-msg guard source not present (maintainer-only; expected in consumer installs) - SKIPPED, commit-message result tracing NOT active."
}

# The POSIX hook runs under Git's bundled sh on Windows too, so install it as the
# canonical pre-commit. (A PowerShell variant lives at scripts/git-hooks/pre-commit.ps1.)
Copy-Item $src $dest -Force
Write-Host "[OK] Installed DZP unified pre-commit hook: $dest"
Write-Host "    Guards: publish-branch skip, append-only docs, protected paths,"
Write-Host "    and protocol state validation."
Write-Host "    Protects: protocol/, .claude/agents/, protocol.config.yaml, and other"
Write-Host "    custom_agent_security.file_protection.immutable_paths entries."
Write-Host "    Override a single commit with: git commit --no-verify"

# ISS-IDGOVDEFAULT-9.13.0-001: this is the documented re-run/upgrade home for
# the issue-ID governance bootstrap (D153/D154/D155) -- best-effort, LOUD,
# never blocks or fails hook installation. Backfills legacy citations then
# flips issue_governance.enabled -> true, unless opt_out: true is set. Safe
# to run every time (idempotent no-op once already enabled/opted-out).
$bootstrapScript = Join-Path $root 'scripts/idgov/bootstrap.py'
if (Test-Path $bootstrapScript) {
    $pythonBin = $null
    foreach ($cand in @('python3', 'python')) {
        if (Get-Command $cand -ErrorAction SilentlyContinue) { $pythonBin = $cand; break }
    }
    if ($pythonBin) {
        & $pythonBin $bootstrapScript --repo-root $root
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "idgov bootstrap did not complete cleanly (non-fatal, hook install still succeeded)."
        }
    } else {
        Write-Warning "No python3/python found on PATH -- skipped issue-ID governance bootstrap (non-fatal)."
    }
} else {
    Write-Warning "idgov bootstrap script not present -- skipped (expected on pre-v9.13.0 installs)."
}
