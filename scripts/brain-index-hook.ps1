# SEC-INDEXHOOKKILL-9.13.0-001 remediation (2026-09-04): configurable via env
# var so the tree-kill regression test
# (tests/brain/test_cli.py::test_powershell_hook_timeout_kills_whole_process_tree)
# can force a short timeout instead of waiting out the default. Falls back to
# the default whenever the env var is unset, empty, or not a positive integer.
function Get-DzpPositiveIntSetting {
  param([string]$Name, [int]$Default)
  $Raw = [System.Environment]::GetEnvironmentVariable($Name)
  if ($Raw) {
    $Parsed = 0
    if ([int]::TryParse($Raw, [ref]$Parsed) -and $Parsed -gt 0) { return $Parsed }
  }
  return $Default
}

# ISS-HOOKTIMEOUTSHORT-9.13.0-001 (2026-09-16): the default was 30 SECONDS.
# A real incremental index of this repository was measured at ~37s on
# 2026-09-16 (383 files / 1137 chunks upserted), so the hook tree-killed a
# PERFECTLY HEALTHY indexer on an ordinary run, with no other defect present
# -- and it did so at the most expensive possible moment, after the embedding
# model had already been loaded. Nothing detected it because every timeout
# test set DZP_INDEX_HOOK_TIMEOUT_SECONDS explicitly; the shipped DEFAULT was
# the one value nothing exercised.
#
# WHY NOT SIMPLY A BIGGER NUMBER. The right elapsed-time bound depends on
# corpus size, machine speed, whether the embedding model is cached, and
# whether this is a first full index or an incremental one -- it is not a
# constant, and any constant large enough to be safe for a big corpus is far
# too large to bound a genuinely WEDGED indexer holding brain.db. So the
# bound is split in two, and only the second one is a time limit on WORK:
#
#   1. $IdleTimeoutSeconds -- the real bound. Kills only when the child stops
#      making OBSERVABLE PROGRESS. The progress signal is growth of the
#      child's own stderr log, which the real indexer writes continuously
#      (brain.py::_progress emits one "[cortex:index] files=N/M ..." line per
#      file, plus model-download/HuggingFace output). This is
#      corpus-size-INDEPENDENT by construction: a 10-file index and a
#      100,000-file index are both "healthy" exactly as long as they keep
#      reporting, and both are "wedged" the moment they stop. It is armed
#      only AFTER the child's first stderr byte is seen (see the poll loop
#      below), so a legitimately silent child is never killed by it.
#   2. $TimeoutSeconds -- a backstop ceiling only, for the pathological case
#      of a child that produces endless output while never finishing.
#      Defaulted to 900s to match cortex.index_lock.STALE_SECONDS: a run that
#      has exceeded the staleness contract is one the REST of the system
#      already considers dead, so killing it there is the one elapsed-time
#      number in this system that is not arbitrary.
#
# A long ceiling is only SAFE because of BUG-HOOKSTDERRDEATH-9.13.0-001's fix
# below: the child now survives its host, so a harness that gives this hook
# less time than the ceiling no longer destroys the index in progress -- it
# just stops watching it.
$TimeoutSeconds = Get-DzpPositiveIntSetting -Name 'DZP_INDEX_HOOK_TIMEOUT_SECONDS' -Default 900
$IdleTimeoutSeconds = Get-DzpPositiveIntSetting -Name 'DZP_INDEX_HOOK_IDLE_SECONDS' -Default 180
if (-not $env:PYTHONIOENCODING) {
  $env:PYTHONIOENCODING = "utf-8"
}

function Write-CortexHookLog {
  param([string]$Message)
  try {
    if ($script:CortexDataDir) {
      $LogRoot = $script:CortexDataDir
    } else {
      $LogRoot = Join-Path $env:LOCALAPPDATA "dzp-cortex"
    }
    New-Item -ItemType Directory -Force -Path $LogRoot | Out-Null
    # ISS-HOOKHOSTDEATHFLAKE-9.13.0-001 (AMD10-71, 2026-10-10): NOT Add-Content.
    # Under Windows PowerShell 5.1 -- the only PowerShell stock Windows ships --
    # Add-Content opens the file with a share mode that DENIES READERS for the
    # duration of each append, so anything reading index.log while the hook logs
    # (an operator tailing it, `brain status`, the host-death tests' poll loop)
    # gets "The process cannot access the file" / PermissionError. Measured
    # 2026-10-10 with a Python reader polling a 5.1 writer: Add-Content denied
    # 58005 of 66631 reads; File.AppendAllText and a FileShare.ReadWrite
    # FileStream denied 0; pwsh 7 Add-Content denied 0. It was the root cause of
    # the intermittent PermissionError in two tests/brain/test_cli.py hook tests
    # (4 of 30 solo runs on a clean tree). An explicit FileStream makes the
    # share mode a stated property instead of a host-version accident. Append
    # mode + one Write call keeps each line a single append; UTF-8 without a
    # BOM matches every other writer of this file (brain.py, the POSIX hook).
    $LogFile = Join-Path $LogRoot "index.log"
    $LogBytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes(
      "$(Get-Date -Format o) $Message" + [System.Environment]::NewLine)
    $LogStream = New-Object System.IO.FileStream(
      $LogFile,
      [System.IO.FileMode]::Append,
      [System.IO.FileAccess]::Write,
      [System.IO.FileShare]::ReadWrite)
    try { $LogStream.Write($LogBytes, 0, $LogBytes.Length) } finally { $LogStream.Dispose() }
  } catch { }
}

# ISS-INDEXHOOKNULL-9.13.0-001 (2026-09-04): every historical index.log entry
# since 2026-06-13 reads "index hook failed: You cannot call a method on a
# null-valued expression." -- the generic PowerShell text for invoking a
# method on $null. Two sites in the pre-fix version of this script could
# produce that EXACT text: (1) `(python -c "...").Trim()` when the python
# invocation fails and prints nothing to stdout, and (2)
# `$Process.WaitForExit(...)` when `Start-Process -PassThru` completes
# without throwing AND without returning a process object (a documented,
# non-terminating Start-Process failure mode distinct from the terminating
# Win32Exception it throws when the target executable genuinely cannot be
# found -- see the missing-interpreter path below, which throws a DIFFERENT,
# specific message and was never the source of the recorded text). Root
# cause: this hook trusted bare `"python"` PATH resolution with ZERO
# validation, then launched it via Start-Process's hidden-window +
# fully-redirected-I/O code path -- exactly the combination most likely to
# hit App Execution Alias / CreateProcess edge cases on Windows (confirmed:
# `Get-Command python` on the reference machine resolves ONLY to
# %LOCALAPPDATA%\Microsoft\WindowsApps\python.exe, a Version-0.0.0.0 stub,
# not a real binary -- functional under ordinary shell invocation but an
# unreliable Start-Process -PassThru target). The POSIX sibling
# (scripts/brain-index-hook.sh) was already hardened against unreliable bare
# `python`/`python3` PATH resolution in v9.12.0 Wave B1 (CODE-001, Toji audit
# 2026-08-03) via scripts/lib/python-probe.sh; this fix brings the same
# validate-before-trust discipline to the PowerShell hook, PLUS replaces
# Start-Process with [System.Diagnostics.Process]::Start(), which cannot
# return null -- it either yields a live Process object or throws a genuine,
# specific exception.
$DzpPythonMinMinor = 9

# Test-DzpPythonCandidate: mirrors _dzp_python_is_valid() in
# scripts/lib/python-probe.sh. Get-Command only proves a NAME resolves to
# SOME executable on PATH -- it says nothing about whether that executable
# is a working Python 3 interpreter. This actually INVOKES the candidate and
# checks sys.version_info.
# SEC-INDEXHOOKKILL-9.13.0-003 (Megumi finding, folded in per ISS-HOOKNOENFORCE-
# 9.13.0-P2-001 remediation): Test-DzpPythonCandidate / Resolve-DzpPython
# previously invoked candidate interpreters via the bare `&` call operator,
# which blocks SYNCHRONOUSLY with NO timeout -- a hanging PATH stub (a
# broken shim, a misbehaving wrapper) could hang this probe, and therefore
# the entire hook, indefinitely, BEFORE any of the hook's own timeout/kill
# machinery further down even exists to bound anything. Bounded here via the
# same [System.Diagnostics.Process]::Start() + WaitForExit(ms) pattern
# already used for the main indexer launch below, with Stop-DzpProcessTree
# reused on timeout so a hanging probe can't leave its own orphan either.
# ISS-HOOKPS51-9.13.0-001 (USER ruling D156, 2026-09-16): SUPPORT Windows
# PowerShell 5.1, do not merely detect it. `ProcessStartInfo.ArgumentList` is
# a .NET CORE (2.1+) API; on .NET Framework -- which is what Windows
# PowerShell 5.1, the ONLY PowerShell stock Windows ships, runs on -- the
# property does not exist and evaluates to $null. Measured on the reference
# machine 2026-09-15: powershell.exe 5.1.26100.9444 -> `ArgumentList is null:
# True`; pwsh 7.6.6 -> `False`. Calling `.Add()` on that $null throws "You
# cannot call a method on a null-valued expression" -- the EXACT generic text
# ISS-INDEXHOOKNULL-9.13.0-001 was raised to eliminate, reintroduced at two
# new sites (the bounded probe below and the main indexer launch) by that
# issue's own fix. Both sites now use ArgumentList when it is present and
# fall back to a correctly-quoted `.Arguments` string when it is not.
#
# This helper is the SINGLE shared implementation of that fallback. It
# implements the Windows native-argument quoting rules that
# CommandLineToArgvW (and the MSVC runtime's argv parser, which CPython uses)
# invert on the child side:
#   - an argument is quoted iff it is EMPTY or contains space, tab, or a
#     double quote (an unquoted empty argument would vanish entirely;
#     unquoted whitespace would split one argument into several);
#   - a literal `"` is escaped as `\"`;
#   - a run of backslashes is literal UNLESS it immediately precedes a `"`
#     (including the CLOSING quote this helper appends), in which case the
#     run is DOUBLED -- otherwise the last backslash escapes the quote and
#     the argument boundary silently moves. A path ending in `\` (e.g.
#     "C:\Program Files\Python\") is the common real-world trigger.
# Argument quoting is an injection class, so this is verified against the
# argv a real child process actually receives after the OS re-parses the
# command line, not against the emitted string's spelling
# (tests/brain/test_cli.py::test_native_arg_string_round_trips_adversarial_arguments,
# run under BOTH hosts).
function ConvertTo-DzpNativeArgString {
  param([string[]]$Arguments)
  $Parts = New-Object System.Collections.Generic.List[string]
  $Quote = [char]0x22       # "
  $Backslash = [char]0x5C   # \
  # Canonical ArgvQuote triggers on newline and vertical tab as well as space,
  # tab and quote (CODE-ARGQUOTECTRLCHAR-9.13.0-P3-001, Megumi P3-3). No
  # exploit path exists for any current caller -- CommandLineToArgvW and the
  # MSVC CRT delimit on space and tab ONLY, and Win32 forbids control
  # characters in path components -- so this is HARDENING, not a fix, and it
  # carries no RED: a round-trip test with an embedded newline passes with or
  # without it (Megumi declined to specify one for exactly that reason). It is
  # here so the now-SHARED helper is correct by construction rather than by
  # accident of its present inputs.
  $NeedsQuoting = [char[]]@([char]0x20, [char]0x09, [char]0x0A, [char]0x0B, $Quote)  # space, tab, LF, VT, quote
  foreach ($Arg in $Arguments) {
    $Value = [string]$Arg
    if ($Value.Length -gt 0 -and $Value.IndexOfAny($NeedsQuoting) -lt 0) {
      $Parts.Add($Value)
      continue
    }
    $Builder = New-Object System.Text.StringBuilder
    [void]$Builder.Append($Quote)
    $PendingBackslashes = 0
    foreach ($Char in $Value.ToCharArray()) {
      if ($Char -eq $Backslash) {
        $PendingBackslashes++
        continue
      }
      if ($Char -eq $Quote) {
        # Double the preceding backslash run, then escape the quote itself.
        [void]$Builder.Append([string]$Backslash * ($PendingBackslashes * 2 + 1))
        [void]$Builder.Append($Quote)
      } else {
        if ($PendingBackslashes -gt 0) {
          [void]$Builder.Append([string]$Backslash * $PendingBackslashes)
        }
        [void]$Builder.Append($Char)
      }
      $PendingBackslashes = 0
    }
    # Trailing run immediately precedes the closing quote: double it.
    if ($PendingBackslashes -gt 0) {
      [void]$Builder.Append([string]$Backslash * ($PendingBackslashes * 2))
    }
    [void]$Builder.Append($Quote)
    $Parts.Add($Builder.ToString())
  }
  return ($Parts -join ' ')
}

function Invoke-DzpBoundedProbe {
  param(
    [string]$FilePath,
    [string[]]$Arguments,
    [int]$TimeoutMilliseconds = 5000
  )
  $StartInfo = New-Object System.Diagnostics.ProcessStartInfo
  $StartInfo.FileName = $FilePath
  # ISS-HOOKPS51-9.13.0-001 site 1 of 2 (the bounded interpreter probe, the
  # FIRST thing this hook does after the git-repo check -- so under 5.1 this
  # site alone aborted the entire hook before any indexing could begin).
  if ($null -ne $StartInfo.ArgumentList) {
    foreach ($Arg in $Arguments) { $StartInfo.ArgumentList.Add($Arg) }
  } else {
    $StartInfo.Arguments = (ConvertTo-DzpNativeArgString $Arguments)
  }
  $StartInfo.UseShellExecute = $false
  $StartInfo.CreateNoWindow = $true
  $StartInfo.RedirectStandardOutput = $true
  $StartInfo.RedirectStandardError = $true
  $Proc = $null
  try {
    $Proc = [System.Diagnostics.Process]::Start($StartInfo)
  } catch {
    return $null
  }
  $StdoutTask = $Proc.StandardOutput.ReadToEndAsync()
  $null = $Proc.StandardError.ReadToEndAsync()  # drain and discard -- probes don't need stderr
  if (-not $Proc.WaitForExit($TimeoutMilliseconds)) {
    try { Stop-DzpProcessTree -RootProcessId $Proc.Id | Out-Null } catch { }
    return $null
  }
  try {
    $StdoutText = $StdoutTask.GetAwaiter().GetResult()
  } catch {
    $StdoutText = ""
  }
  return [PSCustomObject]@{ ExitCode = $Proc.ExitCode; StdOut = $StdoutText }
}

function Test-DzpPythonCandidate {
  param([string]$Candidate)
  $ProbeResult = Invoke-DzpBoundedProbe -FilePath $Candidate -Arguments @(
    "-c", "import sys; sys.exit(0 if (sys.version_info[0] == 3 and sys.version_info[1] >= $DzpPythonMinMinor) else 1)"
  )
  if ($null -eq $ProbeResult) { return $false }
  return ($ProbeResult.ExitCode -eq 0)
}

# Resolve-DzpPython: python3-first-then-python, matching dzp_python_probe()
# in scripts/lib/python-probe.sh for cross-platform parity. Returns the
# RESOLVED ABSOLUTE PATH (never the bare name), so the indexing launch below
# never re-resolves "python" through PATH search a second time inside a
# different, less reliable code path.
#
# SEC-INDEXHOOKKILL-9.13.0-001 (Megumi @remediation-required, 2026-09-04): a
# validated candidate ($Cmd.Source) can itself be a Windows App Execution
# Alias FORWARDER (e.g. the Microsoft Store %LOCALAPPDATA%\Microsoft\
# WindowsApps\python.exe stub) rather than the real interpreter binary --
# Test-DzpPythonCandidate happily validates it because the forwarder DOES
# launch a genuine Python 3 interpreter that satisfies the version check, it
# just does so as a CHILD process. Launching $Cmd.Source directly further
# down then makes [System.Diagnostics.Process]::Start()'s returned PID the
# FORWARDER's PID, not the real interpreter's -- confirmed live on the
# review machine (PID 8436 real python3.12, parented by PID 18020 the
# forwarder). A timeout-driven kill of that PID alone kills the forwarder
# while the real interpreter (and brain.db's lock on it) survives
# unbounded. Fix: resolve `sys.executable` of the validated candidate and
# return THAT absolute path, so every PID this script manages from here on
# is always the real interpreter, never a forwarder.
#
# ISS-HOOKNOPYFOUND-9.13.0-001 (2026-09-16): PATH discovery alone is not
# enough on Windows, and the reference machine proves it. Measured live in
# index.log: four consecutive
# "index hook skipped; no python3/python interpreter found on PATH" entries
# (21:27:19, 21:27:34, 21:36:26, 21:36:34 local). The bounded probe was
# behaving CORRECTLY -- the only `python`/`python3` on that machine's PATH is
# the Microsoft Store WindowsApps app-execution-alias STUB, which hangs on
# startup, so the probe timed out and rightly refused it. That is stock
# Windows configuration, not an exotic one: the alias ships enabled by
# default, and it SHADOWS nothing, because there is nothing behind it until
# the user installs the Store Python. The consequence was total: auto-indexing
# dead on the machine, and (because this hook is fail-soft, and must stay so)
# nothing surfaced to the user but a log line they have no reason to read.
#
# Two additional sources are consulted, in this order, each validated by the
# SAME bounded probe as PATH candidates -- no source is trusted because of
# where it came from:
#
#   1. $env:DZP_PYTHON_EXE -- an explicitly CONFIGURED interpreter, tried
#      FIRST. This is the escape hatch for any machine whose discovery is
#      broken in a way this script cannot anticipate, and trying it first
#      also means such a machine never pays the probe timeout for the
#      hanging PATH stubs. (Deliberately an environment variable rather than
#      a key in brain.config.yaml: reading that YAML requires a working
#      Python interpreter, which is precisely what is missing here.)
#   2. The `py` launcher -- installed by default by every python.org Windows
#      installer, registered by the installer itself rather than by a PATH
#      entry, and NOT shadowed by the Store alias. `py -3` names the real
#      interpreter on exactly the machines where bare `python` cannot. The
#      path it prints is then validated like any other candidate.
#
# NOT implemented, deliberately: registry (HKLM/HKCU Software\Python\
# PythonCore) and well-known-install-root globbing. Both were considered and
# rejected for this row -- they cover the shrinking residue of installs that
# have neither `py` nor PATH nor configuration, and neither can be exercised
# hermetically by a test on an arbitrary machine. Shipping an unexercised
# discovery branch in the code path whose failure mode is "silently indexes
# nothing" is the trade this row exists to stop making, not one to repeat.
function Resolve-DzpPython {
  # (source-label, path-or-name, needs-PATH-resolution) candidates in priority order.
  $Candidates = New-Object System.Collections.Generic.List[object]
  if ($env:DZP_PYTHON_EXE) {
    $Candidates.Add(@{ Source = "DZP_PYTHON_EXE"; Value = $env:DZP_PYTHON_EXE; Resolve = $false })
  }
  foreach ($Name in @("python3", "python")) {
    $Candidates.Add(@{ Source = "PATH $Name"; Value = $Name; Resolve = $true })
  }
  foreach ($Entry in $Candidates) {
    $Exe = $Entry.Value
    if ($Entry.Resolve) {
      $Cmd = Get-Command $Exe -ErrorAction SilentlyContinue | Select-Object -First 1
      if (-not $Cmd) { continue }
      $Exe = $Cmd.Source
    }
    if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) { continue }
    if (-not (Test-DzpPythonCandidate $Exe)) { continue }
    $RealExe = Get-DzpRealInterpreterPath $Exe
    if ($RealExe) { return [PSCustomObject]@{ Path = $RealExe; Source = $Entry.Source } }
    # sys.executable resolution failed, timed out, or returned nothing: do
    # NOT fall back to the possibly-forwarder candidate -- that is exactly
    # the unvalidated trust SEC-INDEXHOOKKILL-9.13.0-001 removed. Treat this
    # candidate as invalid and try the next one.
  }
  # The `py` launcher, last: it costs an extra process launch, so it is only
  # reached when nothing cheaper worked.
  $PyCmd = Get-Command "py" -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($PyCmd) {
    $PyProbe = Invoke-DzpBoundedProbe -FilePath $PyCmd.Source -Arguments @("-3", "-c", "import sys; print(sys.executable)")
    if ($PyProbe -and $PyProbe.ExitCode -eq 0 -and $PyProbe.StdOut) {
      $PyExe = $PyProbe.StdOut.Trim()
      # Validated like every other candidate -- `py` naming a path is not
      # evidence that the path is a working Python 3 at this repo's floor.
      if ($PyExe -and (Test-Path -LiteralPath $PyExe -PathType Leaf) -and (Test-DzpPythonCandidate $PyExe)) {
        $RealExe = Get-DzpRealInterpreterPath $PyExe
        if ($RealExe) { return [PSCustomObject]@{ Path = $RealExe; Source = "py launcher" } }
      }
    }
  }
  return $null
}

# Extracted from Resolve-DzpPython so every candidate source runs the IDENTICAL
# forwarder-collapse step (SEC-INDEXHOOKKILL-9.13.0-001): resolve the
# candidate's own sys.executable, so every PID this script manages is the real
# interpreter and never an App Execution Alias forwarder whose death leaves the
# real interpreter -- and its brain.db lock -- running unbounded.
function Get-DzpRealInterpreterPath {
  param([string]$Candidate)
  $ProbeResult = Invoke-DzpBoundedProbe -FilePath $Candidate -Arguments @("-c", "import sys; print(sys.executable)")
  if ($ProbeResult -and $ProbeResult.ExitCode -eq 0 -and $ProbeResult.StdOut) {
    $RealExe = $ProbeResult.StdOut.Trim()
    if ($RealExe) { return $RealExe }
  }
  return $null
}

# Stop-DzpProcessTree: SEC-INDEXHOOKKILL-9.13.0-001 defense-in-depth. Kills
# the given root PID AND every descendant it spawned (`taskkill /T`), not
# just the immediately-launched process -- so even a real interpreter that
# itself spawns further child processes (e.g. a multiprocessing worker
# during real indexing) cannot be orphaned by a timeout-driven kill.
# Output is captured (never leaked to the console the hidden hook has none
# of) and the caller logs the returned outcome string verbatim, per
# Megumi's Q2 request that the timeout log line state whether the kill
# actually succeeded.
function Stop-DzpProcessTree {
  param([int]$RootProcessId)
  try {
    $TaskkillOutput = & taskkill /PID $RootProcessId /T /F 2>&1
    $TaskkillExitCode = $LASTEXITCODE
    if ($TaskkillExitCode -eq 0) {
      $KilledCount = (@($TaskkillOutput) | Select-String -Pattern "SUCCESS" -SimpleMatch).Count
      if ($KilledCount -lt 1) { $KilledCount = 1 }
      return "process tree terminated ($KilledCount process$(if ($KilledCount -ne 1) { 'es' }))"
    } else {
      return "WARNING: process tree kill failed: $($TaskkillOutput -join ' ')"
    }
  } catch {
    return "WARNING: process tree kill failed: $_"
  }
}

try {
  # ISS-INDEXHOOKNULL-9.13.0-001: a THIRD null-valued-expression site, found
  # only after the interpreter-resolution and CortexDataDir fixes above were
  # verified against a real invocation OUTSIDE a git repo -- the most easily
  # triggered case of all (any cwd that is not inside a git worktree). `git
  # rev-parse --show-toplevel` prints nothing to stdout and exits nonzero
  # when cwd is not inside a repo; the captured pipeline output is then
  # $null, and `.Trim()` on it reproduces the exact same generic text.
  # Guarded the same way as the other two sites: check for empty/null output
  # before calling a method on it, and log something specific and
  # actionable instead. $script:CortexDataDir is not set yet at this point,
  # so this goes to the $env:LOCALAPPDATA fallback in Write-CortexHookLog --
  # matching brain-index-hook.sh, which also silently no-ops outside a repo
  # (its `[ -n "$repo" ]` guard), except this hook additionally logs why.
  $RepoRaw = (git rev-parse --show-toplevel 2>$null)
  if (-not $RepoRaw) {
    Write-CortexHookLog "index hook skipped; not inside a git repository"
    exit 0
  }
  $Repo = [string]$RepoRaw
  # ISS-NESTEDINSTALLROOT-9.13.1-P2-001: a DZP install can sit in a folder of another git repository, where git's top
  # level is the outer project. When this script and the current folder share one git top level, use the install that
  # holds it.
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

  $Resolved = Resolve-DzpPython
  if (-not $Resolved) {
    # ISS-HOOKNOPYFOUND-9.13.0-001: the message now names the remedy. The
    # historical wording ("...found on PATH") is PRESERVED VERBATIM as the
    # first clause: it is what the shipped log-reading surfaces match on
    # (cortex.health.index_hook_health), and it is what the existing
    # regression test asserts. Only the actionable half is new.
    Write-CortexHookLog ("index hook skipped; no python3/python interpreter found on PATH, " +
      "via the py launcher, or in `$env:DZP_PYTHON_EXE. Set DZP_PYTHON_EXE to a Python 3.9+ " +
      "executable to enable automatic Cortex indexing on this machine.")
    exit 0
  }
  $script:PythonExe = $Resolved.Path
  $script:PythonSource = $Resolved.Source

  $Brain = Join-Path $Repo ".protocol-state/brain/brain.py"
  # B6: pass $Repo as a DATA argument (sys.argv[1]) rather than interpolating
  # it into the Python source string.  Interpolation breaks on paths that
  # contain single-quotes and can alter the snippet being executed.
  $CortexDataDirRaw = & $script:PythonExe -c "import sys; from pathlib import Path; repo=Path(sys.argv[1]).resolve(); sys.path.insert(0, str(repo/'.protocol-state'/'brain')); from cortex import config, paths; cfg=config.load(repo); print(paths.data_dir(repo, cfg))" $Repo 2>$null
  # ISS-INDEXHOOKNULL-9.13.0-001: guard the OTHER null-valued-expression site
  # explicitly. A python failure here (import error, config.load exception,
  # etc.) previously produced no stdout, so `(python -c ...).Trim()` called
  # .Trim() on $null.
  if ($LASTEXITCODE -ne 0 -or -not $CortexDataDirRaw) {
    Write-CortexHookLog "index hook failed: could not resolve Cortex data dir (python exit $LASTEXITCODE, interpreter $($script:PythonExe))"
    exit 0
  }
  $script:CortexDataDir = $CortexDataDirRaw.Trim()
  New-Item -ItemType Directory -Force -Path $script:CortexDataDir | Out-Null
  # ISS-HOOKNOENFORCE-9.13.0-P2-001: index.lock is no longer created, reaped,
  # or removed by THIS script. Lock ownership moved into brain.py itself
  # (cortex/index_lock.py, opted into below via --own-lock), so cleanup runs
  # inside the SAME process that does the indexing -- independent of whether
  # THIS hook's own host process survives long enough to reach WaitForExit
  # or the `finally` block at the bottom of this file. Proven gap this
  # closes: index.log had ZERO entries since 2026-09-04T11:20 across
  # multiple later orphan/stale-lock recurrences (2026-09-04, 2026-09-11,
  # 2026-09-15), because this hook's pwsh host was itself killed (inferred:
  # Claude Code session teardown) before its own WaitForExit/timeout/finally
  # cleanup ever ran -- and the OLD lock, owned entirely by this script,
  # went with it. The staleness contract (900s) is unchanged; it now lives
  # in cortex.index_lock.STALE_SECONDS (reused from cortex.recover
  # .clear_stale_lock's existing default -- one shared constant, not
  # re-declared here or there).
  #
  # ISS-INDEXHOOKNULL-9.13.0-001: [System.Diagnostics.Process]::Start()
  # replaces Start-Process -PassThru here. Unlike Start-Process, it cannot
  # complete without either returning a live Process object or throwing a
  # genuine, specific exception -- there is no silent-null code path. The
  # stderr stream is drained asynchronously, started BEFORE WaitForExit, to
  # avoid the classic redirected-pipe deadlock (a child that writes enough
  # stderr to fill the OS pipe buffer before anyone reads it would otherwise
  # hang forever waiting for a reader that only starts after WaitForExit).
  Write-CortexHookLog "index hook: interpreter $($script:PythonExe) (source: $($script:PythonSource))"

  # BUG-HOOKSTDERRDEATH-9.13.0-001 (2026-09-16) -- THE defect that made every
  # preceding fix in this file insufficient. The launch below used to set
  # `RedirectStandardError = $true` on a [System.Diagnostics.Process]::Start()
  # ProcessStartInfo. That makes the child's stderr an ANONYMOUS PIPE WHOSE
  # READ END IS OWNED BY THIS HOST PROCESS. When the host dies -- which is the
  # ORDINARY case this hook is built around, a SessionEnd hook whose harness
  # tears it down -- the pipe breaks, and the child is killed by the broken
  # pipe AT ITS NEXT STDERR WRITE. The real indexer writes stderr continuously
  # (brain.py::_progress, one line per file), so in practice it died almost
  # immediately. ISS-HOOKNOENFORCE-9.13.0-P2-001's delegated lock still ran the
  # child's `finally`, so index.lock was released cleanly and every log line
  # and every test looked healthy -- while `last_index` never advanced. That is
  # exactly how this survived tests, two unions and two security reviews: the
  # regression test's stub wrote NO stderr, so the test was green and the real
  # thing was not. (Measured A/B, single variable, host killed 1.5s after
  # launch: child_writes_stderr=True -> ran_to_completion=False;
  # child_writes_stderr=False -> ran_to_completion=True; identical on
  # powershell 5.1 and pwsh 7.)
  #
  # THE FIX: give the child a FILE for stderr instead of a host-owned pipe.
  # A file handle is inherited by the child and remains valid for the child's
  # whole life regardless of what happens to this host. This is exactly what
  # the POSIX sibling (scripts/brain-index-hook.sh) has always done with
  # `2>>"$log_root/index.log"`, which is why it never had this defect.
  #
  # WHY Start-Process. .NET Framework's ProcessStartInfo cannot redirect a
  # child stream to a FILE -- only to a host-owned pipe -- and the
  # ArgumentList property that .NET Core would offer does not exist there at
  # all (ISS-HOOKPS51-9.13.0-001). Measured alternatives: `cmd.exe /c "... 2>>
  # file"` also survives, but interposes a command PARSER on a command line
  # built from the repo path, and cmd expands %VAR% even inside double quotes
  # -- an injection/corruption surface on any repo path containing '%', which
  # nothing can escape away in a /c command line. `Start-Process
  # -RedirectStandardError <file>` survives with NO shell in the loop, so the
  # only parsing rules that apply are CommandLineToArgvW's, which
  # ConvertTo-DzpNativeArgString above already implements and which
  # tests/brain/test_cli.py::test_native_arg_string_round_trips_adversarial_arguments
  # verifies against the argv a real child actually receives.
  #
  # TWO MEASURED Start-Process HAZARDS, both handled explicitly below:
  #   (a) -ArgumentList's ARRAY form is a naive space-join on BOTH hosts --
  #       measured 2026-09-16, a repo path "C:\dzp ab\repo with space\trail\\"
  #       arrived at the child as FOUR separate arguments under pwsh 7 AND
  #       powershell 5.1. The single PRE-QUOTED string form arrives intact on
  #       both. Passing the array would be a silent argument-splitting bug on
  #       every repo path containing a space.
  #   (b) -PassThru can return $null (the documented non-terminating
  #       Start-Process failure mode ISS-INDEXHOOKNULL-9.13.0-001 was raised
  #       over). Guarded explicitly, with its own specific message -- never
  #       dereferenced blind.
  #   (c) On Windows PowerShell 5.1, $Process.ExitCode is UNREADABLE (returns
  #       nothing) unless the handle is cached before the process is reaped --
  #       measured 2026-09-16: without `$null = $p.Handle` the 5.1 run
  #       reported EXITCODE=[] for a child that exited 3; with it, [3]. pwsh 7
  #       is unaffected. Without this line the exit-code and stderr logging
  #       below would silently stop working under the ONLY host stock Windows
  #       ships.
  # AMD10-122 (ISS-INDEXADMISSION-9.13.0-001): the CLI child is the admission boundary. Profile `hook`
  # = ONE resource-gate measurement, no wait: this hook must never block session end. A refusal
  # exits 75, which the `exited with code` line below records in index.log (and `brain status`
  # reports as a hook warning); the lifecycle's own required index covers the gap.
  $IndexArguments = @($Brain, "--repo", $Repo, "index", "--incremental", "--own-lock", "--admission-profile", "hook")
  $IndexArgString = ConvertTo-DzpNativeArgString $IndexArguments
  # A DEDICATED file, never index.log itself: -RedirectStandardError TRUNCATES
  # its target at launch, so pointing it at index.log would destroy the hook's
  # own history on every run. It is also deliberately a STABLE name rather
  # than a per-run one, so it cannot accumulate; the previous run's content is
  # replaced, and the content of interest is copied into index.log below.
  $StderrLog = Join-Path $script:CortexDataDir "index-stderr.log"
  # SEC-HOOKSTDOUTPIPE-9.13.0-P2-001 (Megumi Tier-3 review, 2026-09-16):
  # -RedirectStandardError alone redirects ONE stream. With
  # UseShellExecute=$false and no stdout redirect the child INHERITS this
  # host's stdout -- which this host inherited from the harness -- so it still
  # held a handle whose lifetime it does not control. When the HARNESS exits
  # (the SessionEnd teardown this hook exists for) that pipe loses its reader
  # and the child dies at its next stdout write: BUG-HOOKSTDERRDEATH-9.13.0-001
  # exactly, on the sibling stream. Measured 2026-09-16 under BOTH hosts with a
  # pipe-owning parent added to the kill: 2 failed (stdout) vs 2 passed
  # (identical harness, progress on stderr) -- the stream is the only variable.
  # cortex/ingest.py:559-562 records this codebase's real incident of the same
  # shape. The POSIX sibling never had either defect because it redirects BOTH
  # streams (brain-index-hook.sh: `>/dev/null 2>>"$log_root/index.log"`).
  #
  # A SEPARATE path is required: Start-Process rejects identical redirect
  # targets. Like the stderr log this is a stable name (truncated at launch, so
  # it cannot accumulate) and never index.log itself, and it doubles as
  # post-mortem evidence of what the indexer printed when the host did not
  # survive to record anything.
  $StdoutLog = Join-Path $script:CortexDataDir "index-stdout.log"

  # ISS-HOOKNOENFORCE-9.13.0-P2-001: log the launch attempt BEFORE starting
  # the process, so evidence of it exists even if THIS host process is
  # killed at the worst possible moment (between logging and the launch
  # actually completing). This is deliberately the LAST log line that can be
  # lost to host death for the happy path -- everything from here on
  # (brain.py's own --own-lock lock lines, and this script's own
  # success/timeout/exit-code lines below) is either owned by the
  # independent child process or is best-effort as before.
  Write-CortexHookLog "index hook: launching indexer (own-lock)"

  $Process = $null
  try {
    $Process = Start-Process -FilePath $script:PythonExe -ArgumentList $IndexArgString `
      -PassThru -NoNewWindow -RedirectStandardError $StderrLog -RedirectStandardOutput $StdoutLog
  } catch {
    Write-CortexHookLog "index hook failed to start python process ($($script:PythonExe)): $_"
  }
  if ($null -eq $Process) {
    # Hazard (b). Distinct from the catch above (which reports a genuine
    # exception) so the two are never confused by a log reader.
    Write-CortexHookLog "index hook failed to start python process ($($script:PythonExe)): Start-Process returned no process object"
  }

  if ($Process) {
    # Hazard (c) -- must precede any ExitCode read. Best-effort: a failure
    # here costs only the exit-code detail, never the indexing run.
    try { $null = $Process.Handle } catch { }
    Write-CortexHookLog "index hook: launched pid $($Process.Id)"

    # Progress-bounded wait (ISS-HOOKTIMEOUTSHORT-9.13.0-001). Polls once a
    # second rather than blocking for the whole ceiling, so the idle bound can
    # be observed at all.
    # CODE-HOOKWALLCLOCK-9.13.0-P3-001 (Megumi P3-5): UTC, never local
    # wall-clock. Across a DST fall-back a local clock steps BACKWARD an hour,
    # which silently extends this ceiling by up to an hour and can make the
    # idle delta negative, suppressing the watchdog for the same window --
    # the exact pattern this project's clock-authority family
    # (ISS-TIMEAUTH-9.12.0-001, ADR D5) governs. UtcNow has no DST steps.
    # Megumi specified NO test for this and was right to: a "uses UtcNow"
    # assertion is a rule-7 artifact test, and the discriminating form needs a
    # real DST transition. Taken on the reasoning, labelled as such.
    $Deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    $LastProgressAt = [DateTime]::UtcNow
    $LastStderrLength = -1
    $IdleWatchdogArmed = $false
    $KillReason = $null
    while ($true) {
      if ($Process.WaitForExit(1000)) { break }
      $Now = [DateTime]::UtcNow
      if ($Now -gt $Deadline) { $KillReason = "timed out after ${TimeoutSeconds}s"; break }
      # Progress signal: growth of the child's own stderr log. FileInfo
      # .Refresh() was measured (2026-09-16, both hosts) to track a file being
      # appended to by a live child -- 125 -> 251 -> 355 -> 485 bytes across
      # successive polls. Any failure to read it leaves $Length at -1, which
      # simply means "no signal this poll".
      $Length = -1
      try {
        $Info = New-Object System.IO.FileInfo $StderrLog
        $Info.Refresh()
        if ($Info.Exists) { $Length = $Info.Length }
      } catch { }
      if ($Length -gt $LastStderrLength) {
        $LastStderrLength = $Length
        $LastProgressAt = $Now
        # ARM ONLY AFTER THE FIRST OBSERVED BYTE. A child that legitimately
        # writes nothing at all (a quiet stub, a future --quiet indexer) must
        # never be killed for silence it was never going to break; for such a
        # child only the absolute ceiling applies. This is the fail-safe
        # direction: the watchdog can fail to fire, never fire wrongly.
        if ($Length -gt 0) { $IdleWatchdogArmed = $true }
      } elseif ($IdleWatchdogArmed -and
                ($Now - $LastProgressAt).TotalSeconds -ge $IdleTimeoutSeconds) {
        $KillReason = "killed after no progress for ${IdleTimeoutSeconds}s"
        break
      }
    }
    if ($KillReason) {
      # SEC-INDEXHOOKKILL-9.13.0-001: kill the WHOLE process tree, not just
      # $Process.Id, and log whether that actually succeeded (Megumi Q2).
      $TreeKillOutcome = Stop-DzpProcessTree -RootProcessId $Process.Id
      Write-CortexHookLog "index hook ${KillReason}; $TreeKillOutcome"
    } else {
      # SEC-INDEXHOOKKILL-9.13.0-002 PRESERVED: the "database is locked"
      # discrimination and the verbatim "index hook stderr:" line are
      # unchanged in WORDING and in MEANING -- only their SOURCE moved, from
      # a host-owned pipe to the child's own stderr file. Reading a file the
      # child has closed is strictly more reliable than draining a pipe:
      # there is no deadlock window and no partial read.
      $ExitCode = $null
      try { $ExitCode = $Process.ExitCode } catch { }
      if ($null -ne $ExitCode -and $ExitCode -ne 0) {
        Write-CortexHookLog "index hook exited with code $ExitCode"
        try {
          $StderrContent = [System.IO.File]::ReadAllText($StderrLog)
          if ($StderrContent) {
            $StderrTrimmed = $StderrContent.Trim()
            if ($StderrTrimmed) {
              Write-CortexHookLog "index hook stderr: $StderrTrimmed"
              if ($StderrTrimmed -match '(?i)database is locked') {
                Write-CortexHookLog "index hook skipped; another indexer holds brain.db (SQLite database is locked)"
              }
            }
          }
        } catch { }
      } elseif ($null -eq $ExitCode) {
        Write-CortexHookLog "index hook finished; exit code unavailable from this PowerShell host"
      } else {
        # ISS-INDEXHOOKNULL-9.13.0-001: log the happy path too. Previously the
        # only way to tell "the hook ran and indexed successfully" from "the
        # hook never fired at all" was silence in BOTH cases.
        Write-CortexHookLog "index hook succeeded; exit code 0"
      }
    }
  }
} catch {
  Write-CortexHookLog "index hook failed: $_"
}
# ISS-HOOKNOENFORCE-9.13.0-P2-001: no `finally` lock cleanup here anymore --
# index.lock is owned end-to-end by the launched brain.py process itself
# (cortex/index_lock.py via --own-lock above), not by this script. See the
# comment above the Process.Start() call for the full rationale.

exit 0
