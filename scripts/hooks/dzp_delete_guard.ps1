# G5 -- Harness delete guard PowerShell dispatcher (AMD10-55 batch 3,
# ISS-LIVEDATADIRDELETE-9.13.0-001). Locates a Python 3.9+ interpreter and
# runs dzp_delete_guard.py, forwarding stdin (the PreToolUse JSON payload
# Claude Code sends) and this process's own exit code unchanged.
#
# INTERPRETER RESOLUTION (mirrors scripts/brain-index-hook.ps1's own
# DZP_PYTHON_EXE escape-hatch pattern, kept intentionally simpler here since
# this dispatcher does not need that script's full candidate-scoring logic):
#   1. $env:DZP_PYTHON_EXE, if set and it actually runs.
#   2. `py -3` (the Windows Python launcher).
#   3. `python3`.
#   4. `python` (last -- on stock Windows this commonly resolves to the
#      Microsoft Store app-execution-alias stub, which HANGS rather than
#      erroring; see ISS-HOOKNOPYFOUND-9.13.0-001 and the
#      windows-python-alias-hangs lesson -- tried last, on purpose).
#
# FAIL-OPEN ON MISSING INTERPRETER (disclosed limitation, documented in
# docs/guides/CORTEX_DATA_SAFETY.md): if no interpreter can be found, this
# dispatcher prints a warning to stderr and exits 0 (ALLOW) rather than
# blocking every single Bash/PowerShell command in the session. The G5
# tripwire is defense-in-depth on top of G1-G4's own in-process guards,
# which do not depend on this hook at all.

$ErrorActionPreference = 'SilentlyContinue'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$GuardPy = Join-Path $ScriptDir 'dzp_delete_guard.py'

function Set-DzpProcessArguments {
    param([System.Diagnostics.ProcessStartInfo]$StartInfo, [string[]]$Arguments)
    if ($null -ne $StartInfo.ArgumentList) {
        foreach ($argument in $Arguments) { $StartInfo.ArgumentList.Add($argument) }
    } else {
        # Windows PowerShell 5.1 uses .NET Framework, which only has the single Arguments string. Quote an argument
        # ONLY when it needs it (space, tab or a double quote, or empty): py.exe rejects a quoted "-3" with
        # "Unknown option: -3". The inputs are fixed flags, fixed Python source with no double quotes, or a file path.
        $StartInfo.Arguments = ($Arguments | ForEach-Object {
            if ($_ -eq '' -or $_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
        }) -join ' '
    }
}

function Test-DzpPython {
    param([string]$Candidate, [string[]]$LauncherArguments = @())
    if (-not $Candidate) { return $false }
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $Candidate
        $program = 'import sys; sys.exit(0 if sys.version_info[:2] >= (3,9) else 1)'
        Set-DzpProcessArguments -StartInfo $psi -Arguments ($LauncherArguments + @('-c', $program))
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.UseShellExecute = $false
        $proc = [System.Diagnostics.Process]::Start($psi)
        $proc.WaitForExit(5000) | Out-Null
        if (-not $proc.HasExited) { $proc.Kill(); return $false }
        return ($proc.ExitCode -eq 0)
    } catch {
        return $false
    }
}

$PythonExe = $null
$PythonArgs = @()

if ($env:DZP_PYTHON_EXE -and (Test-DzpPython -Candidate $env:DZP_PYTHON_EXE)) {
    $PythonExe = $env:DZP_PYTHON_EXE
} elseif (Test-DzpPython -Candidate 'py' -LauncherArguments @('-3')) {
    $PythonExe = 'py'
    $PythonArgs = @('-3')
} elseif (Test-DzpPython -Candidate 'python3') {
    $PythonExe = 'python3'
} elseif (Test-DzpPython -Candidate 'python') {
    $PythonExe = 'python'
}

if (-not $PythonExe) {
    [Console]::Error.WriteLine('DZP delete guard (G5): no Python 3.9+ interpreter found -- ALLOWING this command (fail-open, disclosed limitation; see docs/guides/CORTEX_DATA_SAFETY.md). Set DZP_PYTHON_EXE to fix.')
    exit 0
}

$allArgs = $PythonArgs + @($GuardPy)
# Forward the payload as BYTES. Reading it as text and writing it through StandardInput.Write() would re-encode it
# with the console code page and, on Windows PowerShell 5.1 with a UTF-8 console, put a byte-order mark in front of
# the JSON (which made the guard allow a command it should block). Bytes in, the same bytes out, BOM removed, so
# non-ASCII paths survive exactly as they were sent.
$inputStream = [Console]::OpenStandardInput()
$buffer = New-Object System.IO.MemoryStream
$inputStream.CopyTo($buffer)
$payloadBytes = $buffer.ToArray()
if ($payloadBytes.Length -ge 3 -and $payloadBytes[0] -eq 0xEF -and $payloadBytes[1] -eq 0xBB -and $payloadBytes[2] -eq 0xBF) {
    if ($payloadBytes.Length -eq 3) { $payloadBytes = New-Object byte[] 0 } else { $payloadBytes = $payloadBytes[3..($payloadBytes.Length - 1)] }
}
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $PythonExe
Set-DzpProcessArguments -StartInfo $psi -Arguments $allArgs
$psi.RedirectStandardInput = $true
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.UseShellExecute = $false
$proc = [System.Diagnostics.Process]::Start($psi)
$proc.StandardInput.BaseStream.Write($payloadBytes, 0, $payloadBytes.Length)
$proc.StandardInput.BaseStream.Flush()
$proc.StandardInput.Close()
$stdout = $proc.StandardOutput.ReadToEnd()
$stderr = $proc.StandardError.ReadToEnd()
$proc.WaitForExit()
if ($stdout) { [Console]::Out.Write($stdout) }
if ($stderr) { [Console]::Error.Write($stderr) }
exit $proc.ExitCode
