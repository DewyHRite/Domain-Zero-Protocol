# Domain Zero Protocol - Unified Pre-commit Hook (FEAT-GUARD-001, v9.13.1)
# PowerShell equivalent of scripts/git-hooks/pre-commit for PowerShell-driven git
# hook setups.
#
# Run order:
#   1. Secret scan           (SEC-001: protected records always scanned for secrets —
#                              runs BEFORE the publish-branch skip so DZP-v*/release
#                              branches are scanned too, see step 2's comment)
#   2. Publish-branch skip   (DZP-v* / release branches bypass the REMAINING dev-state
#                              checks below, but NOT the secret scan above)
#   3. Append-only guard     (FEAT-GUARD-001: protected docs must only grow)
#   4. Agent/file guard      (FEAT-REQ-001: Cross-Agent Edit Restrictions)
#   5. Protocol validation   (validate-protocol.py --check)
#   6. Issue-id registry gate (FEAT-IDGOV-001: check_issue_ids.py — early
#                              feedback only; actual on/off posture is read
#                              LIVE from protocol.config.yaml
#                              issue_governance.enabled/opt_out at every
#                              invocation — see that config file's own
#                              lifecycle comment (ISS-IDGOVDEFAULT-9.13.0-001)
#                              for the current default; the AUTHORITATIVE
#                              tier is CI -- .github/workflows/idgov-gate.yml,
#                              Phase G2)
#   7. Trigger 19-R gate     (FEAT-TRIGGER19R-9.11.0-001: only runs when
#                              docs/DESIGN-DECISIONS.md is staged; checks the
#                              INDEX version; fail-closed EXCEPT for a
#                              deliberately-absent checker, see DESIGN-001
#                              note below, which loudly skips instead)
#
# DZP_ALLOW_PROTOCOL_EDIT=1 (v9.9.5+): scoped override for stage 4 ONLY (the
# FEAT-REQ-001 protected-path guard). Mirrors DZP_ALLOW_PROTECTED_REWRITE
# (stage 3's override) so a Gojo/USER-authorized protocol change can commit
# without `git commit --no-verify`, which dangerously skips EVERY stage.
# The two overrides are independent and composable: DZP_ALLOW_PROTOCOL_EDIT
# alone does NOT bypass stage 3 (append-only) or stage 5 (validate-protocol).
#
# DZP_ALLOW_MISSING_SECRET_SCAN=1 (F9/F10, v9.9.5+): a THIRD, independent,
# dedicated break-glass override -- for stage 1 ONLY, covering BOTH ways the
# mandatory SEC-001 secret scan can fail to run: (F9) the scanner file
# cannot be found, and (F10) no python3/python runtime is available to RUN
# it even when present. Both used to WARN then allow the commit through;
# stage 1 now fails CLOSED by default in both cases. Never conflated with
# the other two overrides above (stage 3's append-only guard intentionally
# stays best-effort when python is absent; stage 5's validate-protocol.py
# already fails closed independently when python is absent).
#
# DZP_ALLOW_MISSING_APPEND_GUARD=1 (BUG-HOOK-SELF-DISARM-001, v9.9.6+): a
# FOURTH, independent, dedicated break-glass override -- for stage 3 ONLY,
# covering the guard FILE (scripts/check_protected_append_only.py) being
# absent (e.g. deleted, or a distro install missing it). Previously an
# absent guard file silently WARNED-then-passed with no block -- the entire
# FEAT-GUARD-001 append-only check (and the SEC-TOJI-102 stub tripwire it
# also performs) vanished with zero warning, unlike stage 1's F9/F10.
# Stage 3 now fails CLOSED by default when the guard file cannot be found.
# Never reused for, or conflated with, DZP_ALLOW_PROTECTED_REWRITE (a
# legitimate rewrite when the guard IS present and running),
# DZP_ALLOW_PROTOCOL_EDIT (stage 4), or DZP_ALLOW_MISSING_SECRET_SCAN
# (stage 1) -- this is "the append-only guard file itself cannot be found."
#
# DZP_ALLOW_ISSUE_ID_OVERRIDE=1 (FEAT-IDGOV-001, v9.10.0+): a FIFTH,
# independent, dedicated break-glass override -- for stage 6's GENUINE
# REGISTRY VIOLATION path ONLY (the issue-id registry gate,
# scripts/check_issue_ids.py returning non-zero because it found a real
# append-only/E1-E6 violation). Same override name check_issue_ids.py itself
# already documents and implements internally for a genuine registry
# violation (backfill / migration / authorized exception) -- this hook stage
# does not reimplement that bypass logic, it only runs the script and
# propagates its exit code. Never conflated with DZP_ALLOW_PROTECTED_REWRITE,
# DZP_ALLOW_PROTOCOL_EDIT, DZP_ALLOW_MISSING_SECRET_SCAN, or
# DZP_ALLOW_MISSING_APPEND_GUARD.
#
# DZP_ALLOW_MISSING_ISSUE_ID_GATE=1 (SEC-IDGOV-G-001, Megumi Phase G review,
# v9.10.0+): a SIXTH, independent, dedicated break-glass override -- for
# stage 6's DEPENDENCY-GAP path ONLY, covering the gate SCRIPT
# (scripts/check_issue_ids.py) being absent OR no python3/python runtime
# being available to run it. Earlier drafts reused DZP_ALLOW_ISSUE_ID_OVERRIDE
# for BOTH the genuine-violation path above AND this missing-gate fallback --
# Megumi's Phase G review flagged that as the same conflation class
# BUG-HOOK-SELF-DISARM-001 closed for stage 3: an operator setting
# DZP_ALLOW_ISSUE_ID_OVERRIDE=1 to authorize a legitimate content override
# (e.g. a backfill) would unknowingly ALSO mask a broken/missing gate, since
# one flag covered two unrelated risk decisions. This dedicated override
# mirrors DZP_ALLOW_MISSING_APPEND_GUARD's split from
# DZP_ALLOW_PROTECTED_REWRITE exactly. Setting DZP_ALLOW_ISSUE_ID_OVERRIDE
# alone no longer bypasses the missing-gate branches -- only this override
# does. Never conflated with any of the other five overrides above.
#
$ErrorActionPreference = 'Stop'

$root = (& git rev-parse --show-toplevel 2>$null)
if (-not $root) { $root = (Get-Location).Path }
$config = Join-Path $root 'protocol.config.yaml'

# ============================================================================
# 1. SEC-001: PROTECTED-RECORDS SECRET SCAN (compensates the GitHub
#    secret_scanning.yml file-wide path-ignore on dev-notes.md — see that file
#    and scripts/scan_protected_records.py for full rationale)
# ============================================================================
# CodeRabbit PR#108: intentionally runs BEFORE the publish-branch skip (step 2)
# below. DZP-v*/release branches are still real commits that dzp-publish
# produces from real content — the prior ordering let the branch-skip exit
# before this scan ever ran, so a secret staged on a publish branch was never
# caught by this gate at all. Everything else in this hook legitimately does
# not apply to publish branches (dev-state validation, append-only, agent/file
# guard); the secret scan is the one check that must still apply everywhere.
# (Kept in parity with scripts/git-hooks/pre-commit, the POSIX equivalent.)
$secretScan = Join-Path $root 'scripts/scan_protected_records.py'
if (Test-Path $secretScan) {
    $pys = (Get-Command python3 -ErrorAction SilentlyContinue) ?? (Get-Command python -ErrorAction SilentlyContinue)
    if ($pys) {
        & $pys.Source $secretScan
        if ($LASTEXITCODE -ne 0) { exit 1 }
    } else {
        # F10 (CodeRabbit PR#109 round-2, P2): previously WARNED then allowed
        # the commit through -- a missing Python runtime silently skipped the
        # mandatory SEC-001 secret scan. Reuses the SAME
        # DZP_ALLOW_MISSING_SECRET_SCAN override as the scanner-missing
        # branch below (F9) -- no new env var. Scoped to this stage only.
        if ($env:DZP_ALLOW_MISSING_SECRET_SCAN -eq '1') {
            [Console]::Error.WriteLine('[protected-secret-scan] BYPASS: DZP_ALLOW_MISSING_SECRET_SCAN=1 — Python runtime not found, SEC-001 scan SKIPPED (authorized).')
        } else {
            [Console]::Error.WriteLine('[protected-secret-scan] COMMIT BLOCKED: no Python runtime — mandatory SEC-001 secret scan cannot run.')
            [Console]::Error.WriteLine('  Fix: install Python 3, or set DZP_ALLOW_MISSING_SECRET_SCAN=1 git commit ... to bypass (authorized).')
            exit 1
        }
    }
} else {
    # F9 (CodeRabbit PR#109, P2): previously WARNED then allowed the commit
    # through — a missing scanner silently skipped the mandatory SEC-001
    # secret-scan gate. Now fails CLOSED by default, with a dedicated
    # break-glass override (DZP_ALLOW_MISSING_SECRET_SCAN).
    if ($env:DZP_ALLOW_MISSING_SECRET_SCAN -eq '1') {
        [Console]::Error.WriteLine('[protected-secret-scan] BYPASS: DZP_ALLOW_MISSING_SECRET_SCAN=1 — scanner not found, SEC-001 scan SKIPPED (authorized).')
    } else {
        [Console]::Error.WriteLine('[protected-secret-scan] COMMIT BLOCKED: scripts/scan_protected_records.py not found — mandatory SEC-001 secret scan cannot run.')
        [Console]::Error.WriteLine('  Fix: restore the scanner or reinstall via scripts/install-git-hooks.(sh|ps1).')
        [Console]::Error.WriteLine('  Authorized exception: DZP_ALLOW_MISSING_SECRET_SCAN=1 git commit ...')
        exit 1
    }
}

# ============================================================================
# 2. PUBLISH-BRANCH SKIP
# ============================================================================
# The secret scan (step 1, above) already ran and is NOT bypassed by this
# early exit.
$currentBranch = (& git symbolic-ref --short HEAD 2>$null)
if ($currentBranch -match '^DZP-v\d' -or $currentBranch -eq 'release') {
    Write-Host "Publish branch ($currentBranch, distro artifact) — skipping dev-state validation (gated by dzp-publish)."
    exit 0
}

# ============================================================================
# 3. FEAT-GUARD-001: PROJECT DOCUMENTS append-only enforcement
# ============================================================================
# dev-notes.md, security-review.md and domain.record.md must only grow.
# Override a legit rewrite (rotation — as of v9.13.0 A9.14,
# scripts/dzp-rotate.py's hardened engine is the ONLY rotation path; the
# legacy scripts/file-rotate.py and scripts/domain-record-rotate.py are now
# non-executing shims and can no longer produce a legit rewrite here — or
# authorized restore) with DZP_ALLOW_PROTECTED_REWRITE=1.
$guard = Join-Path $root 'scripts/check_protected_append_only.py'
if (Test-Path $guard) {
    $pyg = (Get-Command python3 -ErrorAction SilentlyContinue) ?? (Get-Command python -ErrorAction SilentlyContinue)
    if ($pyg) {
        & $pyg.Source $guard
        if ($LASTEXITCODE -ne 0) { exit 1 }
    } else {
        [Console]::Error.WriteLine('[protected-guard] WARNING: python not found — append-only guard SKIPPED')
    }
} else {
    # BUG-HOOK-SELF-DISARM-001 (Sukuna Bug Hunt 2026-07-11, P1, gap 2): this
    # branch previously did not exist -- a missing guard file silently
    # skipped the ENTIRE FEAT-GUARD-001 append-only check (and the
    # SEC-TOJI-102 stub tripwire), with no warning and no block. Mirrors
    # stage 1's F9 fail-closed structure exactly, with its OWN dedicated
    # break-glass override (see header comment for why this is not
    # DZP_ALLOW_PROTECTED_REWRITE / DZP_ALLOW_PROTOCOL_EDIT /
    # DZP_ALLOW_MISSING_SECRET_SCAN).
    if ($env:DZP_ALLOW_MISSING_APPEND_GUARD -eq '1') {
        [Console]::Error.WriteLine('[protected-guard] BYPASS: DZP_ALLOW_MISSING_APPEND_GUARD=1 — guard not found, FEAT-GUARD-001 append-only check SKIPPED (authorized).')
    } else {
        [Console]::Error.WriteLine('[protected-guard] COMMIT BLOCKED: scripts/check_protected_append_only.py not found — mandatory FEAT-GUARD-001 append-only guard cannot run.')
        [Console]::Error.WriteLine('  Fix: restore the guard or reinstall via scripts/install-git-hooks.(sh|ps1).')
        [Console]::Error.WriteLine('  Authorized exception: DZP_ALLOW_MISSING_APPEND_GUARD=1 git commit ...')
        exit 1
    }
}

# ============================================================================
# 4. FEAT-REQ-001: AGENT / PROTECTED-FILE GUARD (Cross-Agent Edit Restrictions)
# ============================================================================
# Check BOTH sides of renames/copies (a rename FROM a protected path must be
# blocked) and include Deletions. --name-status emits "M<TAB>path", "D<TAB>path",
# "R<score><TAB>old<TAB>new", etc.; collect every path column (skip the status code).
$status = & git diff --cached --name-status --find-renames --diff-filter=ACMRD
if ($status) {
    $staged = @()
    foreach ($line in $status) {
        $parts = $line -split "`t"
        if ($parts.Count -ge 2) { $staged += $parts[1..($parts.Count - 1)] | Where-Object { $_ } }
    }

    if ($staged) {
        # BUG-HOOK-SELF-DISARM-001 residual (P3 fold-in): this fallback must
        # never be a WEAKER list than the config-driven path below -- it now
        # mirrors the same security-critical engine scripts added to
        # protocol.config.yaml immutable_paths, so a degraded (python/yaml
        # unavailable) run of this hook still protects them.
        # SEC-PROTOCOLGUARD-9.13.0-P1-001 (Sukuna plan-first review,
        # 2026-09-08): the three Cortex engine scripts added alongside the
        # engine scripts below -- same rationale (fallback must never be a
        # WEAKER list than the config-driven path). See protocol.config.yaml
        # immutable_paths for the full rationale (secret-redaction gate +
        # --strict exit-code plumbing).
        # WP5b (Gojo-authorized, USER full-remediation directive, 2026-07-30):
        # CLAUDE.md added alongside the engine scripts below -- same rationale
        # (fallback must never be a WEAKER list than the config-driven path).
        # See protocol.config.yaml immutable_paths for the full matcher-
        # semantics writeup (prefix match via StartsWith; a bare filename
        # entry needs no trailing slash, matches only the root file, not
        # protocol/CLAUDE.md or nested docs/**/CLAUDE.md).
        # AMD10-65 r1 (SEC-AGENTSMD-9.13.0-P2-007, USER-authorized 2026-09-29):
        # AGENTS.md added right after CLAUDE.md -- same matcher semantics (bare
        # filename, root file only), same rule (fallback never weaker than config).
        $defaultPaths = @(
            'protocol/', 'CLAUDE.md', 'AGENTS.md', '.claude/agents/',
            '.protocol-state/custom-agent-registry.json',
            '.protocol-state/authorization/', 'protocol.config.yaml',
            'scripts/git-hooks/',
            'scripts/scan_protected_records.py',
            'scripts/check_protected_append_only.py',
            'scripts/validate-protocol.py',
            'scripts/check_branch_record_isolation.py',
            'scripts/distro/assert_version.py',
            'scripts/distro/check_version_stamps.py',
            'scripts/check_issue_ids.py',
            'scripts/backfill_issue_registry.py',
            'scripts/issue_id.py',
            'scripts/idgov/grammar.py',
            'scripts/idgov/registry.py',
            'scripts/idgov/identity.py',
            'scripts/idgov/engine.py',
            'scripts/idgov/__init__.py',
            'scripts/secid.sh',
            'scripts/secid.ps1',
            'scripts/residentid-sukuna.sh',
            'scripts/residentid-sukuna.ps1',
            'scripts/residentid-gojo.sh',
            'scripts/residentid-gojo.ps1',
            'scripts/residentid-yuuji.sh',
            'scripts/residentid-yuuji.ps1',
            '.protocol-state/script_coordinator.py',
            '.protocol-state/script_dependencies.yaml',
            '.protocol-state/brain/cortex_trigger.py',
            '.protocol-state/brain/brain.py',
            '.protocol-state/brain/cortex/ingest.py',
            '.protocol-state/brain/cortex/secret_values.py',
            '.protocol-state/rotation.py',
            'scripts/check_agents_md_sync.py'
        )

        function Get-ProtectedPaths {
            $py = (Get-Command python3 -ErrorAction SilentlyContinue) ?? (Get-Command python -ErrorAction SilentlyContinue)
            if ($py -and (Test-Path $config)) {
                $script = @'
import sys
try:
    import yaml
    cfg = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
    fp = ((cfg.get("custom_agent_security") or {}).get("file_protection") or {})
    for p in (fp.get("immutable_paths") or []):
        print(str(p).strip())
except Exception:
    sys.exit(7)
'@
                try {
                    $out = $script | & $py.Source - $config 2>$null
                    if ($LASTEXITCODE -eq 0 -and $out) { return @($out | Where-Object { $_ }) }
                } catch { }
            }
            return $defaultPaths
        }

        $protected = Get-ProtectedPaths | ForEach-Object { $_.Trim() } | Where-Object { $_ }
        $violations = @()
        foreach ($f in $staged) {
            $ff = $f.Trim()
            foreach ($p in $protected) {
                if ($ff.StartsWith($p)) { $violations += "  $ff    (protected: $p)" }
            }
        }

        if ($violations.Count -gt 0) {
            if ($env:DZP_ALLOW_PROTOCOL_EDIT -eq '1') {
                # Scoped bypass for THIS stage only. Loud, unconditional, never
                # silent. Stage 3 (append-only) and stage 5 (validate-protocol)
                # below are NOT affected by this variable and still run.
                [Console]::Error.WriteLine('')
                [Console]::Error.WriteLine('[protocol-guard] BYPASS: authorized protocol edit (DZP_ALLOW_PROTOCOL_EDIT=1) - FEAT-REQ-001 protected-path check skipped for this commit.')
                [Console]::Error.WriteLine('Staged changes allowed through by this override:')
                [Console]::Error.WriteLine('')
                $violations | ForEach-Object { [Console]::Error.WriteLine($_) }
                [Console]::Error.WriteLine('Append-only guard (stage 3) and validate-protocol.py (stage 5) remain ACTIVE and unaffected.')
                [Console]::Error.WriteLine('')
            } else {
                Write-Host ''
                Write-Host '=================================================================='
                Write-Host '  DZP PROTECTED-FILE COMMIT BLOCKED (Cross-Agent Edit Restrictions)'
                Write-Host '=================================================================='
                Write-Host 'Staged changes modify DZP-protected paths:'
                Write-Host ''
                $violations | ForEach-Object { Write-Host $_ }
                Write-Host ''
                Write-Host 'These files are protected. Sanctioned ways to proceed:'
                Write-Host '  1. Invoke Gojo (Mission Control) for an authorized protocol change.'
                Write-Host '  2. Invoke Sukuna via Gojo for system / protocol updates.'
                Write-Host '  3. Override intentionally:  git commit --no-verify'
                Write-Host '  4. Override just this stage (keeps append-only + validation active): DZP_ALLOW_PROTOCOL_EDIT=1 git commit'
                Write-Host ''
                Write-Host 'Reference: CLAUDE.md (root)  (Cross-Agent Edit Restrictions)'
                Write-Host ''
                exit 1
            }
        }
    }
}

# ============================================================================
# 5. PROTOCOL STATE VALIDATION
# ============================================================================
Write-Host "Running Domain Zero Protocol validation..."

$py = (Get-Command python3 -ErrorAction SilentlyContinue) ?? (Get-Command python -ErrorAction SilentlyContinue)
if ($py) {
    & $py.Source (Join-Path $root 'scripts/validate-protocol.py') --check
    $validationExit = $LASTEXITCODE
} else {
    # M4 (CodeRabbit PR#99): fail-CLOSED when python is absent.
    # The prior code set $validationExit = 0 (fail-OPEN), allowing commits to
    # bypass protocol validation entirely when no python runtime was installed.
    # Protocol validation is a GATE — missing python must block the commit.
    # NOTE: the append-only guard (stage 3, above) is intentionally best-effort
    # / non-fatal when python is absent (it warns and skips). This stage is a
    # hard gate; the distinction is documented in both hooks for clarity.
    [Console]::Error.WriteLine("COMMIT BLOCKED: Python runtime is required for protocol validation (scripts/validate-protocol.py --check).")
    [Console]::Error.WriteLine("Install Python 3 (https://python.org) or bypass intentionally with: git commit --no-verify")
    $validationExit = 1
}

if ($validationExit -ne 0) {
    Write-Host ""
    Write-Host "COMMIT BLOCKED: Protocol validation failed"
    Write-Host ""
    Write-Host "State files have validation errors. Fix the issues above before committing."
    Write-Host ""
    Write-Host "To bypass this check (NOT RECOMMENDED):"
    Write-Host "  git commit --no-verify"
    Write-Host ""
    exit 1
}

Write-Host ""
Write-Host "Protocol validation passed - proceeding with commit"
Write-Host ""

# ============================================================================
# 6. FEAT-IDGOV-001: ISSUE-ID REGISTRY GATE (Phase G1)
# ============================================================================
# check_issue_ids.py enforces the append-only issue-id registry invariants.
# EARLY FEEDBACK ONLY -- the authoritative tier is CI
# (.github/workflows/idgov-gate.yml, Phase G2), which diffs the full push/PR
# range, not just the staged index.
#
# CONFIG-DRIVEN, NOT HARDCODED HERE: protocol.config.yaml
# issue_governance.enabled/opt_out governs whether the gate actually checks
# anything, read LIVE by check_issue_ids.py on every invocation -- see that
# config file's own lifecycle comment (ISS-IDGOVDEFAULT-9.13.0-001) for the
# CURRENT default and rationale; this comment deliberately does not restate
# a posture that can change without a hook edit (ISS-SUKUNASTAMP-9.13.0-001).
# When disabled, check_issue_ids.py itself prints a loud
# "[idgov-gate] DISABLED via config" notice to stderr and exits 0. This stage
# does not duplicate that logic -- it always invokes the script and trusts
# its own config-driven no-op. A genuine registry violation's bypass
# (DZP_ALLOW_ISSUE_ID_OVERRIDE=1) is handled entirely INSIDE
# check_issue_ids.py; this stage just runs the script (inheriting the
# caller's environment) and propagates the result.
$idgovGate = Join-Path $root 'scripts/check_issue_ids.py'
if (Test-Path $idgovGate) {
    $pyi = (Get-Command python3 -ErrorAction SilentlyContinue) ?? (Get-Command python -ErrorAction SilentlyContinue)
    if ($pyi) {
        & $pyi.Source $idgovGate
        if ($LASTEXITCODE -ne 0) { exit 1 }
    } else {
        # SEC-IDGOV-G-001 (Megumi Phase G review, P2): "python runtime not
        # found" dependency-gap case -- distinct from a genuine registry
        # violation. Uses the dedicated DZP_ALLOW_MISSING_ISSUE_ID_GATE
        # override (NOT DZP_ALLOW_ISSUE_ID_OVERRIDE -- see header note).
        if ($env:DZP_ALLOW_MISSING_ISSUE_ID_GATE -eq '1') {
            [Console]::Error.WriteLine('[idgov-gate] BYPASS: DZP_ALLOW_MISSING_ISSUE_ID_GATE=1 — Python runtime not found, issue-id registry gate SKIPPED (authorized).')
        } else {
            [Console]::Error.WriteLine('[idgov-gate] COMMIT BLOCKED: no Python runtime — issue-id registry gate cannot run.')
            [Console]::Error.WriteLine('  Fix: install Python 3, or set DZP_ALLOW_MISSING_ISSUE_ID_GATE=1 git commit ... to bypass (authorized).')
            exit 1
        }
    }
} else {
    # SEC-IDGOV-G-001: the gate SCRIPT itself cannot be found. Same dedicated
    # override as the missing-python branch above; DZP_ALLOW_ISSUE_ID_OVERRIDE
    # (the genuine-violation override check_issue_ids.py implements
    # internally) intentionally does NOT gate this branch anymore.
    if ($env:DZP_ALLOW_MISSING_ISSUE_ID_GATE -eq '1') {
        [Console]::Error.WriteLine('[idgov-gate] BYPASS: DZP_ALLOW_MISSING_ISSUE_ID_GATE=1 — scripts/check_issue_ids.py not found, issue-id registry gate SKIPPED (authorized).')
    } else {
        [Console]::Error.WriteLine('[idgov-gate] COMMIT BLOCKED: scripts/check_issue_ids.py not found — mandatory issue-id registry gate cannot run.')
        [Console]::Error.WriteLine('  Fix: restore the gate or reinstall via scripts/install-git-hooks.(sh|ps1).')
        [Console]::Error.WriteLine('  Authorized exception: DZP_ALLOW_MISSING_ISSUE_ID_GATE=1 git commit ...')
        exit 1
    }
}

# ============================================================================
# 7. FEAT-TRIGGER19R-9.11.0-001: TRIGGER 19-R PUBLIC-EDITION SANITIZATION GATE
# ============================================================================
# docs/DESIGN-DECISIONS.md is the PUBLIC edition of the Sukuna
# decision-provenance report, sourced from records that include the untracked
# domain.record.md. It may never be committed unsanitized. Checks the INDEX
# version (git show :path), the same staged-read convention stage 3's
# append-only guard uses -- not the working-tree copy, which could differ from
# what actually gets committed. Fail-closed: if the file is staged and the
# checker script cannot be found, the commit is blocked. Deliberately NO new
# DZP_ALLOW_* override here -- the break-glass is unstaging the file.
# (Kept in parity with scripts/git-hooks/pre-commit, the POSIX equivalent.)
#
# --diff-filter=d excludes DELETED paths from the trigger (fix round 1,
# FINDING 2): a staged `git rm docs/DESIGN-DECISIONS.md` cannot leak content
# and must not be blocked. Distinct failure mode from the sh hook: on PS 5.1
# a failing native command does NOT terminate under $ErrorActionPreference =
# 'Stop', so without the explicit ExitCode check below a deletion (or any
# other index-read failure) would write an EMPTY temp file, the checker would
# "pass" on 0 bytes, and the commit would slip through SILENTLY.
$stagedNames = & git diff --cached --name-only --diff-filter=d
if ($stagedNames -contains 'docs/DESIGN-DECISIONS.md') {
    $t19rChecker = Join-Path $root 'scripts/check_trigger19r_sanitization.py'
    if (-not (Test-Path $t19rChecker)) {
        # DESIGN-001 (Toji v9.11.0 pre-release audit, MEDIUM): the checker is
        # DELIBERATELY dev-only (publish-manifest.yaml classifies it
        # completeness_dev_only) and never ships, while docs/DESIGN-DECISIONS.md
        # and this hook DO ship to every consumer install. The prior behavior
        # (hard exit 1, "reinstall via install-git-hooks") permanently blocked
        # any commit touching the file on a consumer install, with a
        # remediation that could never actually restore the missing checker
        # (the installer only copies this hook file, never the checker) --
        # trapping the operator with git commit --no-verify as the only
        # escape, which also disables every OTHER stage in this hook.
        # Fix: when the checker is genuinely absent, this is not a violation
        # to block on -- it is an environment where the check cannot run by
        # design. Skip loudly (never silently) and let the commit proceed,
        # per the standing rule "a control that cannot cover a path must say
        # so visibly, never silently" (CLAUDE.md). No new DZP_ALLOW_*
        # override is introduced here: there is no risk decision for an
        # operator to authorize per-commit, since the checker's absence is a
        # deterministic, by-design property of the install, not a choice made
        # at commit time. When the checker IS present (the canonical/dev
        # repo), behavior below is completely unchanged from before this fix
        # -- still fail-closed. (Kept in parity with scripts/git-hooks/pre-commit.)
        [Console]::Error.WriteLine('[t19r-gate] NOT CHECKED: scripts/check_trigger19r_sanitization.py is not present in this install (dev-only tool, not shipped); docs/DESIGN-DECISIONS.md sanitization was NOT verified this commit.')
    } else {
        $pyt = (Get-Command python3 -ErrorAction SilentlyContinue) ?? (Get-Command python -ErrorAction SilentlyContinue)
        if (-not $pyt) {
            [Console]::Error.WriteLine('[trigger19r-gate] COMMIT BLOCKED: no Python runtime — Trigger 19-R sanitization gate cannot run.')
            [Console]::Error.WriteLine('  Fix: install Python 3. No override exists -- unstage the file to proceed.')
            exit 1
        }
        # FINDING 3 (fix round 1): `git show ... | Out-File -Encoding utf8` on
        # PS 5.1 prepends a UTF-8 BOM, so the checked bytes would differ from
        # the actual index blob. Capture the child process's raw stdout BYTE
        # STREAM directly via .NET Process + BaseStream.CopyTo -- no
        # PowerShell text pipeline, no encoding conversion, no BOM --
        # byte-identical to `git show`. This also sidesteps FINDING 2's
        # native-failure trap structurally: the exit code is read from
        # $t19rProc.ExitCode (a .NET property, unaffected by
        # $ErrorActionPreference either way) rather than relying on
        # PowerShell native-command error propagation.
        $t19rTmp = [System.IO.Path]::GetTempFileName()
        $t19rPsi = New-Object System.Diagnostics.ProcessStartInfo
        $t19rPsi.FileName = 'git'
        $t19rPsi.Arguments = 'show :docs/DESIGN-DECISIONS.md'
        $t19rPsi.WorkingDirectory = $root
        $t19rPsi.RedirectStandardOutput = $true
        $t19rPsi.UseShellExecute = $false
        $t19rProc = [System.Diagnostics.Process]::Start($t19rPsi)
        $t19rOutStream = [System.IO.File]::Create($t19rTmp)
        $t19rProc.StandardOutput.BaseStream.CopyTo($t19rOutStream)
        $t19rOutStream.Close()
        $t19rProc.WaitForExit()
        if ($t19rProc.ExitCode -ne 0) {
            Remove-Item -Path $t19rTmp -Force -ErrorAction SilentlyContinue
            [Console]::Error.WriteLine('[trigger19r-gate] COMMIT BLOCKED: cannot read staged docs/DESIGN-DECISIONS.md from the index.')
            exit 1
        }
        & $pyt.Source $t19rChecker --public $t19rTmp --repo-root $root
        $t19rExit = $LASTEXITCODE
        Remove-Item -Path $t19rTmp -Force -ErrorAction SilentlyContinue
        if ($t19rExit -ne 0) {
            [Console]::Error.WriteLine('[trigger19r-gate] COMMIT BLOCKED: staged docs/DESIGN-DECISIONS.md failed sanitization.')
            exit 1
        }
    }
}

# ============================================================================
# 9. FEAT-AGENTSMD-9.13.0-001: AGENTS.md <-> CLAUDE.md SYNC GATE (AMD10-64)
# ============================================================================
# Parity with scripts/git-hooks/pre-commit (see that file's stage 9 header for
# the full rationale). Runs when EITHER root file is staged -- INCLUDING a
# staged deletion (deliberately no diff filter: `git rm AGENTS.md` is exactly
# what the gate's CHECK 1 refuses). Refuses a commit whose staged bytes differ
# from the working tree, because the gate reads the working tree. Fail-closed;
# a missing gate script skips LOUDLY only in a non-dev install (no
# scripts/distro/publish-manifest.yaml). No new DZP_ALLOW_* override. After the
# gate passes the index must still hold BOTH CLAUDE.md and AGENTS.md: the gate
# cannot see `git rm --cached` (the working-tree copy it reads is still there)
# -- SEC-AGENTSMD-9.13.0-P3-002.
# Publish branches (DZP-v* / release) exit at stage 2, BEFORE this stage, so the
# hook never runs this gate there; the pre-publish event of
# .protocol-state/script_dependencies.yaml carries it instead (run with
# --no-override). This stage deliberately does NOT pass --no-override: the
# per-commit break-glass stays legal for an authorized multi-step edit.
$agentsmdStaged = & git diff --cached --name-only -- CLAUDE.md AGENTS.md
if ($agentsmdStaged) {
    $agentsmdGate = Join-Path $root 'scripts/check_agents_md_sync.py'
    if (-not (Test-Path $agentsmdGate)) {
        if (Test-Path (Join-Path $root 'scripts/distro/publish-manifest.yaml')) {
            [Console]::Error.WriteLine('[agentsmd-gate] COMMIT BLOCKED: scripts/check_agents_md_sync.py not found in the DEV repo, but CLAUDE.md or AGENTS.md is staged.')
            [Console]::Error.WriteLine('  Fix: restore the gate script. No override exists for a missing gate.')
            exit 1
        } else {
            [Console]::Error.WriteLine('[agentsmd-gate] NOT CHECKED: scripts/check_agents_md_sync.py is not present in this install; AGENTS.md / CLAUDE.md sync was NOT verified this commit.')
        }
    } else {
        $pya = (Get-Command python3 -ErrorAction SilentlyContinue) ?? (Get-Command python -ErrorAction SilentlyContinue)
        if (-not $pya) {
            [Console]::Error.WriteLine('[agentsmd-gate] COMMIT BLOCKED: no Python runtime -- AGENTS.md sync gate cannot run.')
            [Console]::Error.WriteLine('  Fix: install Python 3. No override exists -- unstage CLAUDE.md / AGENTS.md to proceed.')
            exit 1
        }
        & git diff --quiet -- CLAUDE.md AGENTS.md
        if ($LASTEXITCODE -ne 0) {
            [Console]::Error.WriteLine('[agentsmd-gate] COMMIT BLOCKED: the staged CLAUDE.md / AGENTS.md differs from the working tree.')
            [Console]::Error.WriteLine('  The sync gate reads the working tree, so its verdict would not describe this commit.')
            [Console]::Error.WriteLine('  Fix: stage the whole files (git add CLAUDE.md AGENTS.md) or discard the unstaged edits, then commit again.')
            exit 1
        }
        & $pya.Source $agentsmdGate --root $root
        if ($LASTEXITCODE -ne 0) {
            [Console]::Error.WriteLine('[agentsmd-gate] COMMIT BLOCKED: AGENTS.md is out of sync with CLAUDE.md (or fails a structural check).')
            [Console]::Error.WriteLine('  Fix the file the gate names above. Authorized multi-step edit only: DZP_ALLOW_AGENTSMD_DRIFT=1 git commit ... (CHECK 2/3/6 only).')
            exit 1
        }
        foreach ($agentsmdRootFile in @('CLAUDE.md', 'AGENTS.md')) {
            & git cat-file -e ":$agentsmdRootFile" 2>$null
            if ($LASTEXITCODE -ne 0) {
                [Console]::Error.WriteLine("[agentsmd-gate] COMMIT BLOCKED: the index does not contain $agentsmdRootFile; the gate reads the working tree, so this commit would remove it from the repository unseen.")
                [Console]::Error.WriteLine("  Fix: restore it to the index (git add $agentsmdRootFile), or unstage the removal (git reset -q HEAD -- $agentsmdRootFile), then commit again. No override exists.")
                exit 1
            }
        }
    }
}

exit 0
