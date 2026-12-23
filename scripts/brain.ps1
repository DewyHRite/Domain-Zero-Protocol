$ErrorActionPreference = "Stop"
$Repo = [string](git rev-parse --show-toplevel)
# ISS-NESTEDINSTALLROOT-9.13.1-P2-001: a DZP install can sit in a folder of another git repository, where git's top
# level is the outer project. When this script and the current folder share one git top level, use the install that
# holds it.
# Windows PowerShell 5.1 turns a redirected git message into an error while the preference is Stop.
$ErrorActionPreference = "Continue"
$OwnRoot = Split-Path -Parent $PSScriptRoot
$OwnPrefix = (git -C $OwnRoot rev-parse --show-prefix 2>$null)
$OwnTop = (git -C $OwnRoot rev-parse --show-toplevel 2>$null)
# Compared exactly, spaces and letter case included: git prints the real case of both, and on a case-sensitive disk
# "Client" and "client" are two projects. -ceq is not exact: it ignores some characters. The install is the folder above this script, never a path rebuilt from text.
if ($OwnPrefix -and $OwnTop -and [string]::Equals($OwnTop, $Repo, [StringComparison]::Ordinal)) {
  if (Test-Path -LiteralPath (Join-Path $OwnRoot ".protocol-state/brain/brain.py")) {
    $Repo = $OwnRoot
  }
}
$ErrorActionPreference = "Stop"
if (-not $env:PYTHONIOENCODING) {
    $env:PYTHONIOENCODING = "utf-8"
}
python (Join-Path $Repo ".protocol-state/brain/brain.py") --repo $Repo @args
