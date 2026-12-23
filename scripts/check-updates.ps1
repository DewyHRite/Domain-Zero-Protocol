# DZP downstream update check — READ-ONLY (PowerShell parity).
# Compares THIS install's protocol_version against the canonical 'release' branch.
#
# ONE-WAY INVARIANT: only READS from canonical (raw VERSION.md over HTTPS). Never pushes
# to, modifies, or writes the canonical DZP dev repo. Downstream consumes + reports issues only.
$ErrorActionPreference = "SilentlyContinue"

$Canon   = "https://github.com/DewyHRite/Domain-Zero-Protocol"
# HEAD = repo default branch (latest published DZP-vX.Y.Z) — name-agnostic.
$RawVer  = "https://raw.githubusercontent.com/DewyHRite/Domain-Zero-Protocol/HEAD/VERSION.md"
$Issues  = "$Canon/issues"
$Security = "$Canon/security/advisories"

$Repo  = (git rev-parse --show-toplevel 2>$null)
if (-not $Repo) { $Repo = (Get-Location).Path }
# ISS-NESTEDINSTALLROOT-9.13.1-P2-001: use the install that holds this script when it shares the current folder's git
# top level (same rule as brain.ps1).
$OwnRoot = Split-Path -Parent $PSScriptRoot
$OwnPrefix = (git -C $OwnRoot rev-parse --show-prefix 2>$null)
$OwnTop = (git -C $OwnRoot rev-parse --show-toplevel 2>$null)
# Compared exactly, spaces and letter case included: git prints the real case of both, and on a case-sensitive disk
# "Client" and "client" are two projects. -ceq is not exact: it ignores some characters. The install is the folder above this script, never a path rebuilt from text.
if ($OwnPrefix -and $OwnTop -and [string]::Equals($OwnTop, $Repo, [StringComparison]::Ordinal)) {
    if (Test-Path -LiteralPath (Join-Path $OwnRoot ".protocol-state/project-state.json")) { $Repo = $OwnRoot }
}
$state = Join-Path $Repo ".protocol-state/project-state.json"

$localVer = "?"
if (Test-Path $state) {
    $m = Select-String -Path $state -Pattern '"protocol_version"\s*:\s*"([0-9]+\.[0-9]+\.[0-9]+)"' | Select-Object -First 1
    if ($m) { $localVer = $m.Matches[0].Groups[1].Value }
}

$canonVer = ""
try {
    $body = Invoke-RestMethod -Uri $RawVer -TimeoutSec 15
    $mm = [regex]::Match($body, '[0-9]+\.[0-9]+\.[0-9]+')
    if ($mm.Success) { $canonVer = $mm.Value }
} catch { }

Write-Host "Canonical source : $Canon (branch: release)"
Write-Host "Local version    : $localVer"
if (-not $canonVer) {
    Write-Host "Canonical version: (unreachable - check network, or the 'release' branch is not published yet)"
    Write-Host "Status           : UNKNOWN"
} elseif ($localVer -eq $canonVer) {
    Write-Host "Canonical version: $canonVer"
    Write-Host "Status           : UP TO DATE"
} else {
    Write-Host "Canonical version: $canonVer"
    Write-Host "Status           : UPDATE AVAILABLE (local $localVer -> canonical $canonVer)"
    Write-Host "How to update    : pull the published 'release' branch from canonical (one-way). Never push upstream."
}
Write-Host ""
Write-Host "Report an issue  : $Issues"
Write-Host "Report security  : $Security"
