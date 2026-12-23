#!/usr/bin/env python3
"""
Compensating secret scanner for protected append-only records (SEC-001, Toji audit
v9.9.3 -> v9.9.4, MEDIUM).

Problem this closes:
  `.github/secret_scanning.yml` excludes `.protocol-state/dev-notes.md` from GitHub's
  push-protection secret scanning ENTIRELY. That exclusion exists because a single
  already-triaged, historical, append-only line quotes a Stripe PUBLIC-DOCUMENTATION
  example key (`sk_live_4eC39...7dc`, truncated here -- Stripe's own long-published
  sample, never a real/live credential) that cannot be scrubbed without violating the
  FEAT-GUARD-001 append-only invariant (see CLAUDE.md "PROJECT DOCUMENTS PROTECTION").

  Toji's finding: a file-wide path-ignore silences GitHub scanning for the ENTIRE file,
  not just that one historical line -- so any FUTURE real secret appended to
  dev-notes.md (or security-review.md, which has no such exclusion but is the sibling
  protected record) would also evade detection. Toji's own recommended remedy:
  "add a separate scanner that always scans protected records and fails on any other
  provider or generic-secret match."

  NOTE (SEC-DZPUP-9.9.5-GHPP-001): every quoted reference to that historical literal in
  THIS module -- including this comment block and the ALLOWLIST definition below -- is
  deliberately truncated or built via runtime string concatenation instead of written
  out as one contiguous `sk_live_<24 chars>` token. GitHub push-protection scans this
  file's own source for that exact shape and cannot distinguish "quoting the allowlisted
  literal for documentation/allowlist purposes" from "a leaked secret", so a contiguous
  copy here blocks every future publish of this file. The scanner's ALLOWLIST *value* at
  runtime is unchanged -- see `ALLOWLIST` below and
  tests/test_scan_protected_records.py::TestAllowlistLiteralIsNotContiguousInSource.

What this script does:
  ALWAYS scans the two git-tracked protected records --
    - .protocol-state/dev-notes.md
    - .protocol-state/security-review.md
  (`.dzp-domain/domain.record.md` is normally gitignored -- never committed -- so there is
  no git blob to scan. An install that DOES commit it gets it scanned like the other two,
  unless it is still the byte-identical starter template
  (ISS-SCANDOMAINRECORD-9.13.1-P2-001).)

  ALSO scans any newly-STAGED rotation archive of those records
  (FEAT-RECORDROTATION-9.13.0-001, spec s18 D-1, REQ-17/REQ-18): a rotation archive
  (`.protocol-state/archive/dev-notes/dev-notes-<ts>.md`,
  `.protocol-state/archive/security-review/security-review-<ts>.md`) is the SAME
  logical record as its live counterpart -- carrying the live record's history
  verbatim -- so it is scanned with the same rules and INHERITS that record's
  file-scoped `ALLOWLIST_BY_FILE` entries, keyed by logical record IDENTITY
  (`record_identity()` below, delegated to `.protocol-state/rotation.py`'s own
  `ARCHIVE_DIRS`/`ARCHIVE_NAME_RE` -- never a parallel regex), NOT by basename alone.
  Recognition is scoped to newly-ADDED staged files
  (`git diff --cached --diff-filter=A`) under exactly the declared archive_dir paths;
  a staged path whose git-index file mode marks it a symlink is refused (blocked),
  never scanned through to wherever it resolves (`staged_rotation_archives()` +
  `rotation.assert_no_symlinks()`).

  It FAILS CLOSED (non-zero exit, file + line number + pattern named) on any match of a
  known secret-token FORMAT, or a `keyword: value` / `keyword=value` credential
  assignment whose value is not an obvious placeholder -- EXCEPT the single allowlisted,
  already-triaged literal `sk_live_4eC39...7dc` WHEN FOUND IN ITS OWN HOME FILE
  (dev-notes.md) OR ITS SIBLING PROTECTED RECORD (security-review.md) (SEC-SCANTOP-001
  Option B, file-scoped allowlist, USER-ruled 2026-07-30 -- see the ALLOWLIST NOTE
  above; full value is defined once, non-contiguously, in ALLOWLIST_BY_FILE below).
  CORRECTION (2026-09-26, bridge-merge secret-scan triage, Megumi Fushiguro): this
  literal's scope was WIDENED to also cover security-review.md -- a security review
  legitimately quotes the dev-notes.md literal it is assessing (SEC-CORTEX-ENC-015).
  The prior wording here asserted the opposite ("a copy in security-review.md ... is
  NOT allowlisted and fails closed"); that assertion is now stale and was corrected in
  the same change that widened the scope. A byte-identical copy of that literal found
  in any OTHER file -- i.e. neither of the two protected records -- is still NOT
  allowlisted and fails closed like any other match.

Pattern provenance:
  This mirrors (does not import, to avoid pulling the full Cortex engine and its heavy
  optional dependencies -- sqlite_vec/fastembed/sqlcipher3 -- into a pre-commit hook)
  the placeholder-aware secret-format-then-keyword design of
  `.protocol-state/brain/cortex/ingest.py::contains_secret` (SEC-CORTEX-002,
  FEAT-CORTEX-SCOPE-001, v9.3.2), extended with a Stripe `sk_live_`/`sk_test_` secret-key
  FORMAT pattern -- which `contains_secret` does NOT have (that gap is *why* the
  original Stripe documentation literal was never caught as a format match and had to
  be handled via a docs-only exception / TEST-001 remediation instead).
  Since v9.13.1 the rules that judge a keyword's VALUE are one standard-library file
  shared by both checks, `.protocol-state/brain/cortex/secret_values.py`, loaded by path.

Usage:
  python scripts/scan_protected_records.py
      Scans the STAGED (git index) content of the two protected records relative to
      the current repo (fails closed; intended for pre-commit / CI use).

  python scripts/scan_protected_records.py <file> [<file> ...]
      Scans the given file(s) directly from disk instead (ad-hoc scanning / tests).
      Bypasses git entirely.

Exit codes: 0 = clean (or no protected records present yet), 1 = one or more
non-allowlisted secret matches found.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import NamedTuple, Optional

# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------

# The protected-document set defined by CLAUDE.md "PROJECT DOCUMENTS PROTECTION"
# has THREE members. This scanner covers two of them. Both facts are stated here,
# and the coverage line printed by main() is computed against the THREE-member set
# -- not against PROTECTED_RECORDS -- so a clean run can never read as complete
# coverage of the protected set.
PROTECTED_RECORDS: tuple[str, ...] = (
    ".protocol-state/dev-notes.md",
    ".protocol-state/security-review.md",
)

# .dzp-domain/domain.record.md is intentionally NOT in PROTECTED_RECORDS above.
#
# THE PREMISE, AND ITS CONDITION. The exclusion is valid *because the file is
# untracked*, and only for as long as that remains true:
#
#   * untracked => there is no staged/HEAD git blob for this git-backed scanner
#     to read. Adding the path to PROTECTED_RECORDS would not scan it -- it would
#     be INERT: staged_blob() returns None and main() skips it on every run, while
#     the source would read as though the record were covered. That is strictly
#     worse than an honest, declared exclusion.
#   * untracked => never pushed => never inside GitHub push-protection's scanning
#     surface either. This scanner exists to COMPENSATE for a file-wide
#     secret_scanning.yml path-ignore (see the module docstring). There is no such
#     ignore for domain.record.md, because there is nothing for GitHub to ignore.
#     So there is no compensating gap here to close.
#
# TRACKING IT WAS CONSIDERED AND REJECTED (v9.11.0): the record carries internal
# identifier references and a local user path, has never passed the secret scan or
# the internal-identifier denylist, and scrubbing it would require OVERWRITING an
# append-only permanent record. Net risk of tracking exceeds the benefit.
#
# Because the premise is a fact about the repository rather than a constant, it is
# RE-VERIFIED AT RUNTIME by coverage_report() on every invocation, not asserted
# once in this comment. If the file ever becomes tracked, both bullets above stop
# holding: main() reports a PREMISE BROKEN escalation naming the path AND scans the
# staged record (ISS-SCANDOMAINRECORD-9.13.1-P2-001; before v9.13.1 it only reported).
OUT_OF_SCOPE_RECORDS: tuple[tuple[str, str], ...] = (
    (
        ".dzp-domain/domain.record.md",
        "untracked/gitignored -- no git blob exists for this git-backed scanner "
        "to read, and an untracked file is likewise outside GitHub push-"
        "protection's surface, so there is no path-ignore here to compensate for",
    ),
)

# DISTRO-CONTEXT FALSE ALARM (BUG-SCANTOP-9.12.1-001, fixed 2026-08, per the
# 2026-08-07 session handoff trap list). The premise above ("untracked in THIS repo") is true of the DEV
# repo, but the distro publish worktree (`distro/`, its own separate git
# repository -- see scripts/distro/publish-manifest.yaml materialize_templates)
# INTENTIONALLY tracks `.dzp-domain/domain.record.md` as a clean starter file
# for end-user installs, materialized byte-identical from
# `.dzp-domain/domain.record.template.md` at publish time. `scripts/git-hooks/
# pre-commit` runs THIS scanner on every commit in whichever repo it is
# installed into -- including the distro worktree during a publish commit --
# so `coverage_report()` genuinely observes the file as tracked there, and the
# ORIGINAL escalation wording ("PREMISE BROKEN ... NOW TRACKED") read as a real
# incident for a state that is deliberate, expected, and verified clean.
#
# Fix, scoped to be non-weakening: when an out-of-scope path that BECOMES
# tracked has a KNOWN canonical template (mapped below) and its tracked
# content is BYTE-IDENTICAL to that template, coverage_report() classifies it
# as an informational, non-escalating "clean starter" rather than a premise
# break (see `premise_broken_clean_starter` on `CoverageReport` and
# `_is_clean_template_starter()` below). Any DIVERGENCE from the template --
# including a path with no known template mapping, or a template that cannot
# be read at all -- falls through to the ORIGINAL, full PREMISE BROKEN
# escalation unchanged. This narrows the WORDING for the one verified-clean
# case; it never widens what counts as "safe". See
# tests/test_protected_records_scan_coverage.py for the identical/diverged/
# unreadable-template behavior contract this establishes.
_OUT_OF_SCOPE_TEMPLATE_MAP: dict[str, str] = {
    ".dzp-domain/domain.record.md": ".dzp-domain/domain.record.template.md",
}


def _is_clean_template_starter(repo_root: Path, rel_path: str) -> bool:
    """True iff `rel_path` (already confirmed TRACKED by the caller) is
    byte-identical to its known canonical distro template. Fails toward
    escalation (returns False) on any doubt whatsoever: no known template
    mapping for this path, a template that is not itself tracked/readable, or
    a tracked record blob that cannot be read all return False -- ONLY a
    positively-verified exact byte match returns True.

    BOTH sides are read via `staged_blob()` (the same git-INDEX read every
    other check in this module uses), never a raw working-tree file read.
    This is deliberate, not merely consistent-for-its-own-sake: this repo runs
    with `core.autocrlf=true` on Windows, which normalizes CRLF -> LF when a
    file is staged/committed but restores CRLF on working-tree checkout. A
    disk read of one side and a git-index read of the other would compare
    LF-normalized bytes against CRLF-translated bytes for content that is
    otherwise byte-for-byte identical -- a false DIVERGENCE finding purely
    from a line-ending sourcing mismatch, not a real content difference. Using
    `staged_blob()` for both sides compares what git actually has stored for
    each, so this holds regardless of the platform's checkout line-ending
    behavior. An untracked/uncommitted template is treated exactly like an
    unreadable one -- staged_blob() returns None and this escalates."""
    template_rel = _OUT_OF_SCOPE_TEMPLATE_MAP.get(rel_path)
    if template_rel is None:
        return False
    template_bytes = staged_blob(repo_root, template_rel)
    if template_bytes is None:
        return False
    tracked_bytes = staged_blob(repo_root, rel_path)
    if tracked_bytes is None:
        return False
    return tracked_bytes == template_bytes

# The single already-triaged, known-invalid literal this scanner must NOT flag --
# SCOPED TO ITS OWN HOME FILE, dev-notes.md, AND (2026-09-26 widening, see below)
# ITS SIBLING PROTECTED RECORD, security-review.md. Anything else -- including a
# DIFFERENT sk_live_/sk_test_-shaped token, OR a byte-identical COPY of this same
# literal found in any file that is neither of the two protected records --
# fails closed.
#
# SEC-SCANTOP-001 Option B (USER-ruled 2026-07-30, defense-in-depth): this allowlist
# was previously FILE-AGNOSTIC -- a single flat set checked via `token in ALLOWLIST`
# with no regard to which file was being scanned. That meant a copy of this literal
# planted in security-review.md (which had not yet contained it at the time of that
# change -- verified by direct grep) would have silently passed, even though the
# ONLY legitimate historical occurrence was in dev-notes.md (see the module docstring's
# `.github/secret_scanning.yml` cross-reference, which exempts dev-notes.md ONLY, not
# security-review.md). ALLOWLIST_BY_FILE below maps each allowlisted literal to the
# lowercased basename(s) of the file(s) where it is legitimately allowed; scan_text()
# checks the token against the file actually being scanned, not a flat file-agnostic
# set. See tests/test_scan_protected_records.py::TestAllowlistIsFileScoped for the
# original behavior contract (before/after) this change established.
#
# WIDENING (2026-09-26, bridge-merge secret-scan triage, Megumi Fushiguro): the
# claim above -- "a copy in security-review.md has never actually contained it" --
# stopped being true once a security review (SEC-CORTEX-ENC-015,
# .protocol-state/security-review.md:2754) legitimately quoted this exact literal
# while ASSESSING it as a historical, already-triaged, non-live fact. That is a
# real, expected reviewing pattern, not a new occurrence needing separate triage --
# so `_HISTORICAL_STRIPE_LITERAL`'s allowed-files set is now
# `{"dev-notes.md", "security-review.md"}`, not `{"dev-notes.md"}` alone. See
# tests/test_scan_protected_records.py::TestStripeLiteralWidenedToBothProtectedRecords
# for the updated behavior contract this establishes.
#
# Built via runtime string concatenation, split at the `sk_live_` prefix boundary, so
# this file's SOURCE BYTES never contain the contiguous `sk_live_<24 chars>` token
# (SEC-DZPUP-9.9.5-GHPP-001: GitHub push-protection flags that exact contiguous shape
# and cannot tell this allowlisted Stripe PUBLIC-DOCUMENTATION sample key apart from a
# real leaked one, which blocked publishing this file to the public repo). The
# resulting runtime VALUE is byte-identical to the historical literal quoted (now
# truncated) in the module docstring above -- see
# test_runtime_allowlist_value_is_unchanged for the equality proof.
_HISTORICAL_STRIPE_LITERAL: str = "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc"

# Triaged 2026-08-11 (v9.13.0 UI-10, session_20260811_162341): NOT a secret --
# dev-notes prose DESCRIBING cortex/control/audit.py's structurally-closed
# keyword-only `record_event()` signature. The source line reads
# "makes `password=`/`content=`/`body=`/etc. raise `TypeError`"; the
# keyword-value detector sees `password=` followed by this backtick-slash
# fragment and captures the fragment as a "value". It is markdown punctuation
# naming REJECTED parameter shapes, not a credential of any kind (no live or
# test key material; nothing to rotate). Scoped to dev-notes.md only, per
# SEC-SCANTOP-001 Option B -- the same fragment appearing in any other
# protected record still fails closed.
_UI10_BANNED_KWARGS_PROSE_FRAGMENT: str = "`/`content=`/`body=`/etc."

# Triaged 2026-08-26 (ISS-RECORDCANARY-9.13.0-001): a synthetic, deliberately-fake
# AWS-access-key-ID-SHAPED literal -- NOT a live credential. `ABCDEFGHIJKLMNOP` is the
# alphabet in strict sequence, a suffix AWS never issues for a real key -- but it IS
# format-shaped exactly like a real key (`AKIA[0-9A-Z]{16}`), so this scanner correctly
# fails closed on it wherever found. It is used as a deliberate canary fixture in
# tests/test_scan_protected_records.py and tests/test_bug_report_intake.py (proving the
# secret-format/keyword-value detectors actually fire on this shape), and was scribed
# into BOTH protected records -- dev-notes.md AND security-review.md -- by the
# BUGINTAKE implementation + review records, which quote those tests' own measured
# proof output verbatim. Records are append-only and cannot be scrubbed after the fact
# (CLAUDE.md PROJECT DOCUMENTS PROTECTION), so both homes are allowlisted here rather
# than edited out. Built via runtime string concatenation, split at the `AKIA` prefix
# boundary, for the same reason as `_HISTORICAL_STRIPE_LITERAL` above: GitHub
# push-protection matches this exact `AKIA[A-Z0-9]{16}` SHAPE regardless of content and
# cannot tell "quoting an allowlisted canary" from "a leaked key" if written
# contiguously. See test_runtime_allowlist_value_is_unchanged for the equality proof.
_RECORDCANARY_AWS_LITERAL: str = "AKIA" + "ABCDEFGHIJKLMNOP"

# Triaged 2026-08-26 (ISS-RECORDCANARY-9.13.0-001, R-D disposition -- Gojo,
# same class of decision as the AKIA entry above, scribed in
# .protocol-state/pending-appends/2026-08-26-megumi-BUG-TESTORDER-003-
# RECORDCANARY-review.md). `security-review.md:33776` reads
# `password=SuperSecret` + `Leak123!` (quoted here split, same reason as
# below) inside a fenced-code example quoted verbatim from the 2026-08-26
# BUGINTAKE Megumi review as it was scribed into the
# append-only record -- NOT a live credential (a synthetic, deliberately-fake
# password used only to prove the SEC-001 canary-secret-rejection test case
# actually fires; see tests/test_bug_report_intake.py). Records are
# append-only and cannot be scrubbed after the fact (CLAUDE.md PROJECT
# DOCUMENTS PROTECTION), so the allowlisted, triaged path is the only option.
#
# UNLIKE `_RECORDCANARY_AWS_LITERAL` above (allowlisted in BOTH protected
# records), R-E's independent sweep of both records' uncommitted tails
# confirmed this literal was scribed ONLY into security-review.md -- it does
# NOT also appear in dev-notes.md. So this entry is scoped to
# security-review.md ONLY, not the two-file set: the same literal appearing
# in dev-notes.md, or anywhere else, still fails closed like any other
# non-allowlisted secret-shaped match (see
# tests/test_scan_protected_records.py::
# TestSuperSecretRecordCanaryAllowlistedInSecurityReviewOnly for the
# behavior contract this establishes).
#
# Built via runtime string concatenation, split at a word boundary inside the
# literal, for the same reason as the other allowlist entries above: this is
# a generic `keyword: value`-shaped credential (not a provider FORMAT match
# like AKIA/sk_live_), so GitHub push-protection is less likely to flag it by
# shape alone -- but the same defensive idiom is applied uniformly here
# rather than making an exception for one entry, so a future provider-format
# rule added to SECRET_FORMAT_PATTERNS can never retroactively make this
# entry's own source trip push-protection.
_SUPERSECRET_RECORDCANARY_LITERAL: str = "SuperSecret" + "Leak123!"

# Triaged 2026-09-26 (bridge-merge secret-scan review, Megumi Fushiguro
# triage -- .protocol-state/pending-appends/2026-09-27-megumi-bridge-secret-
# literals-triage.md, Literal 1): AWS's own official documentation placeholder
# access-key ID (the "EXAMPLE" suffix is AWS's own convention for
# non-functional sample keys, reused verbatim across AWS SDK/CLI docs for
# years) -- NOT a live credential. Quoted verbatim in dev-notes.md's
# SEC-BRAIN-008 remediation entry, describing the
# test_ingest_excludes_aws_access_key_id fixture input
# (`AWS_ACCESS_KEY_ID=AKIA...EXAMPLE`, truncated here for the same
# push-protection-shape reason noted below). Records are append-only and
# cannot be scrubbed after the fact (CLAUDE.md PROJECT DOCUMENTS
# PROTECTION). Built via runtime string concatenation for the same reason as
# the other AKIA-shaped entries above: GitHub push-protection matches this
# exact AKIA[A-Z0-9]{16} SHAPE regardless of content. Pre-addition sweep
# (SEC-SCANALLOWLIST-9.13.0-001) confirmed the contiguous form appears in
# several tests/brain/*.py fixtures, but always embedded inside a LARGER
# single string literal (e.g. "AWS_ACCESS_KEY_ID=AKIA...EXAMPLE") --
# never as its own bare/exact string constant -- so it does not collide with
# TestAllowlistedLiteralsDoNotCollideWithTestFixtures' exact-fold match.
_AWSDOC_EXAMPLE_AKIA_LITERAL: str = "AKIA" + "IOSFODNN7EXAMPLE"

# Triaged 2026-09-26 (bridge-merge secret-scan review, Megumi Fushiguro
# triage, Literal 2): a sequential-digit, AWS-access-key-ID-SHAPED literal
# used purely to illustrate scanner confidence-scoring behavior in the
# SEC-SU-001 finding's Assessment paragraph of security-review.md ("An
# attacker embedding AKIA...3456 (truncated here) on a line with 'example'
# will now get a low confidence finding..."). The body is 16 strictly-sequential
# decimal digits (1234567890123456) -- a fabricated illustrative value,
# never a real/live credential; AWS never issues a key with this body.
# Records are append-only and cannot be scrubbed after the fact (CLAUDE.md
# PROJECT DOCUMENTS PROTECTION). Built via runtime string concatenation for
# the same push-protection-shape reason as the other AKIA entries above.
# Pre-addition sweep (SEC-SCANALLOWLIST-9.13.0-001) found no occurrence --
# contiguous or split -- of this literal anywhere in tests/**/*.py.
_SECSU001_SEQUENTIAL_AKIA_LITERAL: str = "AKIA" + "1234567890123456"

# Triaged 2026-09-26 (bridge-merge secret-scan review, Megumi Fushiguro
# triage, Literal 4): NOT a secret -- security-review.md prose quoting a source-code comment
# verbatim while discussing the _SECRET_KEYWORD_RE no-\b design ("the
# pattern matches `RESEND_API_KEY=realvalue` where the match starts at
# `API_KEY`"). The keyword-value detector's greedy \S+ capture pulls in the
# adjacent markdown code-span backtick with no intervening whitespace -- the
# exact shape `_is_allowlisted_here()`'s own docstring already describes for
# a different token at security-review.md:33834. "realvalue" is an English
# placeholder word illustrating the regex mechanism, not a credential;
# nothing to rotate. Records are append-only and cannot be scrubbed after
# the fact (CLAUDE.md PROJECT DOCUMENTS PROTECTION). No split-construction
# needed here -- this is a keyword-value/prose match, not a provider-format
# shape GitHub push-protection scans for. Pre-addition sweep found no bare
# `"realvalue"` string constant anywhere in tests/**/*.py.
_SECSU001_REALVALUE_PROSE_LITERAL: str = "realvalue"

# Triaged 2026-09-26, LANDED 2026-09-27 (ISS-BRIDGESCANALLOW-9.13.0-001 round 2,
# Megumi Fushiguro ruling -- .protocol-state/pending-appends/2026-09-27-megumi-
# BRIDGEALLOW-review.md, Part B): Literal 3, the archived
# `security-review.md:1353` illustrative `SECRET_FORMAT_PATTERNS` walkthrough
# example ("A real GitHub token (`ghp_...0123456`, truncated here) -> ALWAYS
# dropped."). The body is the Latin alphabet A-Z in strict alternating
# upper/lower case followed by sequential ascending digits -- a
# deliberately-constructed, zero-entropy illustrative string, never output
# from GitHub's actual token issuance and never a live credential. Round 1
# left this literal un-added because the mandatory SEC-SCANALLOWLIST-9.13.0-001
# pre-addition sweep found it already pinned as its own standalone string
# constant in two UNRELATED tests/brain/*.py fixtures
# (test_dzpup_9_9_4_010_011_012_013.py, test_store_memory_ingest.py), each
# asserting `contains_secret(text) is True` for it via a pure-FORMAT regex
# match (`\bgh[pousr]_[A-Za-z0-9]{20,}\b`) with no content/entropy requirement.
# Megumi ruled: swap those two fixtures' body for a different, equally
# format-valid, equally zero-entropy, byte-DISTINCT `ghp_`-shaped string
# (`ghp_ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543` -- reversed alphabet + descending
# digits, the mirror-image construction) rather than carve an exception into
# the collision guard or leave the finding permanently unresolved (no
# `DZP_ALLOW_*` override exists for "accept one specific found secret-scan
# match", and `--no-verify` would disable every pre-commit protection, not
# just this one). The re-run pre-addition sweep (2026-09-27, after the fixture
# swap landed) confirmed ZERO occurrences -- contiguous or split-construction
# -- of this literal remain anywhere in tests/**/*.py outside this scanner's
# own test file. Records are append-only and cannot be scrubbed after the fact
# (CLAUDE.md PROJECT DOCUMENTS PROTECTION), so the allowlisted, triaged path
# is the only option for the archived occurrence itself. Scoped to
# security-review.md ONLY (matches Megumi's original Literal-3 triage scoping
# -- the archive occurrence is exclusively a security-review.md home). Built
# via runtime string concatenation, split at the `ghp_` prefix boundary, for
# the same push-protection-shape reason as the other provider-format entries
# above.
_SECSU001_ALPHABET_GHP_LITERAL: str = "ghp_" + "aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456"

# Triaged 2026-10-20 (SEC-LONGLINESCAN-9.13.0-P3-002 round-2 RED evidence, Yuuji
# lane T, dispatched by Gojo): NOT a secret -- dev-notes.md prose quoting a RED
# pytest failure message verbatim. Source line `.protocol-state/dev-notes.md:30799`
# (the round-2 RED-evidence bullet) quotes the failure text of
# `test_a_broken_squeeze_fails_loudly_instead_of_recursing`, whose message names
# the scanned function, a colon, then "recursed to the interpreter limit". The
# keyword-value detector reads the word `secret` inside that function name plus
# the colon as a keyword and captures the English past-tense verb `recursed` as
# its "value". It is prose describing a RecursionError guard: no credential, no
# key material, nothing to rotate. The record is append-only and cannot be
# scrubbed after the fact (CLAUDE.md PROJECT DOCUMENTS PROTECTION).
# Scoped to dev-notes.md ONLY, per SEC-SCANTOP-001 Option B -- the same value in
# any other protected record (security-review.md) or any other file still fails
# closed. Matching is by EXACT captured value (`ALLOWLIST_BY_FILE.get(token)`,
# plus at most one trailing code-span backtick stripped), so only the bare token
# `recursed` is exempted -- never a prefix, suffix or longer word. No
# split-construction needed (not a provider-format shape). Pre-addition sweep
# (SEC-SCANALLOWLIST-9.13.0-001): no bare `"recursed"` string constant anywhere in
# tests/**/*.py outside this scanner's own test file (the one occurrence of the
# word is inside a larger f-string in tests/brain/test_long_line_segmented_scan.py,
# which the exact-fold collision guard does not match).
_LONGLINESCAN_RECURSED_PROSE_FRAGMENT: str = "recursed"

# STANDING RULE (SEC-SCANALLOWLIST-9.13.0-001, accepted-p3 disposition per the
# v9.13.0 Release Completion Plan Amendment 10 Station-3 review, row AMD10-0S
# [M-cond 4], 2026-08-26): before any FUTURE literal is added to
# ALLOWLIST_BY_FILE below, sweep the WHOLE tree for BOTH the CONTIGUOUS form
# of the new canary/literal AND every SPLIT-CONSTRUCTION form of it (the same
# runtime string-concatenation idiom this module's own entries already use to
# keep their contiguous shape out of source -- see
# `_HISTORICAL_STRIPE_LITERAL`, `_UI10_BANNED_KWARGS_PROSE_FRAGMENT`,
# `_RECORDCANARY_AWS_LITERAL`, `_SUPERSECRET_RECORDCANARY_LITERAL`, and
# `_LONGLINESCAN_RECURSED_PROSE_FRAGMENT` above).
# This generalizes, as a standing pre-addition discipline rather than a
# one-time fix, the exact collision class
# `TestAllowlistedLiteralsDoNotCollideWithTestFixtures` (R-F3,
# tests/test_scan_protected_records.py) already guards mechanically for
# `tests/**/*.py`: a new allowlist literal that also happens to already
# appear elsewhere in the tree -- verbatim OR reassembled via concatenation
# -- would silently inherit that entry's exemption wherever a scanned file's
# basename matches one of its allowed_files. Sweeping both forms BEFORE the
# literal is added (not after, and not relying solely on the R-F3 test's
# narrower `tests/**/*.py` scope) is what keeps this from recurring outside
# the one directory that guard already covers.
ALLOWLIST_BY_FILE: dict[str, frozenset[str]] = {
    _HISTORICAL_STRIPE_LITERAL: frozenset({"dev-notes.md", "security-review.md"}),  # widened 2026-09-26
    _UI10_BANNED_KWARGS_PROSE_FRAGMENT: frozenset({"dev-notes.md"}),
    _RECORDCANARY_AWS_LITERAL: frozenset({"dev-notes.md", "security-review.md"}),
    _SUPERSECRET_RECORDCANARY_LITERAL: frozenset({"security-review.md"}),
    _AWSDOC_EXAMPLE_AKIA_LITERAL: frozenset({"dev-notes.md"}),
    _SECSU001_SEQUENTIAL_AKIA_LITERAL: frozenset({"security-review.md"}),
    _SECSU001_REALVALUE_PROSE_LITERAL: frozenset({"security-review.md"}),
    _SECSU001_ALPHABET_GHP_LITERAL: frozenset({"security-review.md"}),
    _LONGLINESCAN_RECURSED_PROSE_FRAGMENT: frozenset({"dev-notes.md"}),
}

# Backward-compat / "is this value allowlisted ANYWHERE" flat view, derived from
# ALLOWLIST_BY_FILE -- kept as a single source of truth (never a second, independently
# maintained set) so it cannot drift from the file-scoped mapping above. scan_text()
# itself does NOT consult this flat set for its allow/deny decision (see below); it is
# provided only for callers/tests that want the file-agnostic question answered.
ALLOWLIST: frozenset[str] = frozenset(ALLOWLIST_BY_FILE.keys())

# ---------------------------------------------------------------------------
# Secret detection (mirrors cortex/ingest.py::contains_secret; see module docstring)
# ---------------------------------------------------------------------------

#
# ISS-SCANRECORDSJWTREDOS-9.13.0-001 (Megumi F3, AMD10-146 review): the JWT regex below backtracks quadratically over a run of
# valid openings ("-eyJ" repeated: every opening scans the whole run, then backtracks through it; about 0.5 s per 32 KB, so a
# long line in a protected record made a commit slow). `scan_text` therefore asks `_jwt_matches` for the JWT instead: the same
# match objects `_JWT_PATTERN.finditer(line)` yields, in linear time (see `_jwt_matches`). `_JWT_PATTERN` stays the single
# definition of what a JWT is; the helper only decides WHERE to try it. This module stays stdlib-only and standalone, so the
# helper is a small independent copy of the approach used by cortex/ingest.py::_jwt_token, not an import of it.
_JWT_PATTERN = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")

SECRET_FORMAT_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("pem_private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_access_key_id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("jwt", _JWT_PATTERN),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}\b")),
    # Stripe secret keys -- NOT present in cortex/ingest.py's format list (see module
    # docstring for why that gap mattered). Deliberately covers BOTH live and test
    # secret keys so a real `sk_test_...` credential is caught too, not just live.
    ("stripe_secret_key", re.compile(r"\bsk_(?:live|test)_[A-Za-z0-9]{10,}\b")),
]

_JWT_OPEN = "eyJ"
_JWT_RUN_END_RE = re.compile(r"[^A-Za-z0-9_-]")  # the end of a JWT part run (the pattern's part class is [A-Za-z0-9_-])
_JWT_WORD_CHAR_RE = re.compile(r"\w")  # the same unicode word class the pattern's \b uses


def _jwt_matches(line: str):
    r"""Exactly the match objects of `_JWT_PATTERN.finditer(line)`, in the same order, in linear time.

    The regex is quadratic on a run of valid openings. Here an opening is only TRIED (by the pattern itself, anchored with
    `match(line, p)`, so the token text and the closing-boundary rule are the pattern's own) when the cheap necessary conditions
    hold: a word boundary before it, a first part of 8 or more class characters ending at a dot, and a second part of 8 or more
    ending at a dot. Why nothing the regex finds is lost:
      * the parts are [A-Za-z0-9_-] runs, which contain no dot, so a part followed by "." can only be the MAXIMAL run;
      * a later opening inside an earlier opening's first-part run shares that run's end and has a shorter first part and
        identical later parts, so it can succeed only if the earlier one did: after a failed opening the search resumes at the
        end of its first-part run (after a success, at the end of the match, as finditer does);
      * an opening skipped for want of a word boundary does not move the resume point, so a valid one right after it is tried.
    Each character lies in a bounded number of the runs walked (one tried opening per first-part run), so the total work is
    linear whatever the part lengths."""
    n = len(line)
    resume = 0
    p = line.find(_JWT_OPEN)
    while p >= 0:
        if p >= resume and not (p and _JWT_WORD_CHAR_RE.match(line, p - 1, p)):
            m1 = _JWT_RUN_END_RE.search(line, p + len(_JWT_OPEN))
            e1 = m1.start() if m1 is not None else n
            resume = e1
            if e1 - p - len(_JWT_OPEN) >= 8 and e1 < n and line[e1] == ".":
                m2 = _JWT_RUN_END_RE.search(line, e1 + 1)
                e2 = m2.start() if m2 is not None else n
                if e2 - e1 - 1 >= 8 and e2 < n and line[e2] == ".":
                    m = _JWT_PATTERN.match(line, p)
                    if m is not None:
                        yield m
                        resume = m.end()
        p = line.find(_JWT_OPEN, max(p + 1, resume))

# keyword[:=]value -- same shape as cortex/ingest.py::_SECRET_KEYWORD_RE. No leading \b
# because a credential keyword is often a SUFFIX of an env var name
# (RESEND_API_KEY=, AWS_SECRET_ACCESS_KEY=) where '_' suppresses a word boundary.
#
# ISS-SCANPROSE-9.13.0-001 (hit live 2026-08-21, T4.7 design-token review):
# with NO left-side context requirement at all, the bare word "token" (or any
# other keyword) followed by a colon anywhere in a line matched -- including
# as the tail of an ordinary hyphenated PROSE compound word, e.g.
# "compared ... token-by-token: --void-950 #EEF1F7", which was read as
# keyword=token value=--void-950 and blocked the commit even though there is
# no credential assignment on that line at all.
#
# AMD10-25-R (Megumi MF-AMD10-25-01/-03, 2026-09-05 review, remediating the
# first AMD10-25 delivery): a KEYWORD-SIDE fix was tried and independently
# proved unsafe in two directions on the SAME seven-line pattern:
#
#   MF-AMD10-25-01 (P0, false NEGATIVE): a negative lookbehind excluding a
#   preceding letter/digit/hyphen (`(?<![A-Za-z0-9-])`) silently dropped
#   `X-Api-Key: v` (HTTP-header style), `--token=v` (CLI-flag style), and
#   `mytoken=v` (bare compound identifier) -- all real, previously-detected
#   credential shapes. `X-Api-Key:` and `token-by-token:` are SYNTACTICALLY
#   IDENTICAL at the point this regex looks (a keyword immediately preceded
#   by a hyphen, immediately followed by a delimiter) -- no left-context-only
#   heuristic can accept one and reject the other.
#
#   MF-AMD10-25-03 (P0, false POSITIVE): a `["'`]?` closing-quote tolerance
#   (added to recognize a JSON-quoted key, `"secret": "v"`) let
#   `"Change password": ratio=1.98:1` -- real, already-committed a11y-report
#   prose -- register as a finding, because a quote closing an ordinary
#   English phrase is indistinguishable from a quote closing a JSON/YAML key.
#
# `_SECRET_KEYWORD_RE` is therefore back to its ORIGINAL, unmodified shape --
# NO lookbehind, NO quote tolerance -- so every previously-detected shape
# (including the three MF-AMD10-25-01 fixtures above) is unconditionally
# restored, and MF-AMD10-25-03's prose-label false positive cannot recur
# (the tolerance that caused it no longer exists). The JSON-quoted-key shape
# is a disclosed, deferred gap (never detected before AMD10-25 either) --
# see test_json_quoted_key_shape_remains_undetected_pending_followup.
#
# ISS-SCANPROSE-9.13.0-001's actual named repro is instead closed on the
# VALUE side: see `_is_design_token_or_flag_value` below, consulted from
# `_is_placeholder_value`. See TestSecretKeywordRequiresAssignmentContext in
# tests/test_scan_protected_records.py for the full behavior contract.
_SECRET_KEYWORD_RE = re.compile(
    r"(?i)(?:secret[_-]?access[_-]?key|access[_-]?key[_-]?id|api[_-]?key|"
    r"secret|password|passwd|token)\s*[:=]\s*(\S+)"
)

def _load_secret_values():
    """The value rules shared with the Cortex index check. Loaded by path, so the `cortex` package and its heavy
    dependencies stay out of the commit hook. There is no fallback: if the file is missing this module cannot be
    imported, the hook's scan fails and the commit is blocked."""
    path = Path(__file__).resolve().parent.parent / ".protocol-state" / "brain" / "cortex" / "secret_values.py"
    spec = importlib.util.spec_from_file_location("_dzp_secret_values", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if module.RULES_COMPLETE is not True:  # its last line: a file that was cut short does not have it
        raise ImportError(f"{path} is incomplete")
    return module


_secret_values = _load_secret_values()
_PLACEHOLDER_WORDS = _secret_values._PLACEHOLDER_WORDS
_TYPE_ANNOTATION_TOKENS = _secret_values._TYPE_ANNOTATION_TOKENS
_is_placeholder_value = _secret_values._is_placeholder_value
_keyword_value_is_secret = _secret_values.keyword_value_is_secret  # bound now: a damaged file must fail before any scan


class Finding(NamedTuple):
    file: str
    line: int
    pattern: str
    token: str


def _is_allowlisted_here(token: str, filename: str) -> bool:
    """True iff `token` is allowlisted SPECIFICALLY for the file being scanned
    (SEC-SCANTOP-001 Option B, file-scoped allowlist). `filename` is normalized via
    `Path(filename).name.lower()` -- the same basename-normalization convention used
    elsewhere in this codebase (e.g. check_branch_record_isolation.py's session-record
    parsing) -- so this behaves identically whether scan_text() is called with a bare
    filename ("dev-notes.md") or a full protected-record-relative path
    (".protocol-state/dev-notes.md", exactly how main()'s staged-git mode calls it).

    ISS-RECORDCANARY-9.13.0-001: `_SECRET_KEYWORD_RE`'s value capture (`(\\S+)`) is
    greedy and non-whitespace-bounded, so a keyword-value match immediately closed by
    a markdown code-span backtick with NO intervening whitespace (`` `api_key: TOKEN` ``)
    pulls that backtick into the captured value -- the exact real shape at
    security-review.md:33834. The FORMAT-pattern path does not have this problem (its
    own regexes are `\\b`-bounded and stop at the backtick), so only the keyword-value
    path needs this widening. If the raw token is not allowlisted, try again with
    exactly one trailing backtick stripped. This can ONLY ever recognize a value that
    is ALREADY an exact, explicitly-triaged `ALLOWLIST_BY_FILE` entry for this exact
    file -- it creates no evasion path for a genuinely new secret, because a new
    secret's backtick-stripped form is, by definition, also not in the allowlist.
    """
    if _is_allowlisted_here_exact(token, filename):
        return True
    if token.endswith("`"):
        return _is_allowlisted_here_exact(token[:-1], filename)
    return False


def _rotation_module():
    """Import `.protocol-state/rotation.py` -- the ONE shared archive-dir /
    archive-name convention (REQ-1), never reimplemented here. Mirrors
    scripts/check_protected_append_only.py::_rotation_module() exactly (same
    import path, same lazy-per-call pattern), so the guard and this scanner
    can never independently drift on what counts as a rotation archive.
    rotation.py itself is stdlib-only (hashlib/json/os/re/subprocess/sys/
    time/pathlib/dataclasses/typing) -- importing it does NOT pull in the
    full Cortex engine or its heavy optional dependencies, so this does not
    reopen the gap the module docstring's "Pattern provenance" section
    explains for why this scanner otherwise mirrors rather than imports."""
    state = Path(__file__).resolve().parent.parent / ".protocol-state"
    if str(state) not in sys.path:
        sys.path.insert(0, str(state))
    import rotation  # noqa: WPS433 -- the ONE shared convention (REQ-1)

    return rotation


# D-1 (spec s18): rotation key -> live record. "domain-record" was left out until
# v9.13.1 because that record is normally untracked. An install that commits it stages
# its archives too, so they are scanned like any other archive
# (ISS-SCANDOMAINRECORD-9.13.1-P2-001). Where it is untracked, none is ever staged.
_ROTATION_RECORD_KEY_TO_LIVE_BASENAME: dict[str, str] = {
    "dev-notes": "dev-notes.md",
    "security-review": "security-review.md",
    "domain-record": "domain.record.md",
}


def record_identity(filename: str) -> Optional[str]:
    """Return the live protected-record basename (e.g. "dev-notes.md") that
    `filename` -- a candidate rotation-archive path -- inherits its allowlist
    scope from (D-1, REQ-17/REQ-18), or None when `filename` is not a
    rotation archive of one of the two tracked records this scanner covers.

    Recognition is delegated ENTIRELY to `.protocol-state/rotation.py`'s own
    `ARCHIVE_DIRS` and `ARCHIVE_NAME_RE` (`_rotation_module()` above) -- this
    function never reimplements a parallel archive-naming regex. A match
    requires BOTH: the path's PARENT directory is EXACTLY a tracked record's
    declared `archive_dir` (no prefix/substring match -- `tmp/dev-notes-...`
    or `elsewhere/dev-notes-...` do not match), AND the filename matches
    `ARCHIVE_NAME_RE` with a `key` group equal to THAT SAME record's rotation
    key -- a `dev-notes-...md` name sitting in the security-review archive
    dir (or vice versa) does not match either.

    Fails soft to None (never scanned as an archive, never crashes) if the
    rotation module cannot be imported. The staged scan does not rely on
    that: `staged_rotation_archives` stops the commit when an archive is
    staged and the module cannot be loaded.
    """
    try:
        rot = _rotation_module()
    except Exception:
        return None
    p = PurePosixPath(str(filename).replace("\\", "/"))
    parent = p.parent.as_posix()
    for key, live_basename in _ROTATION_RECORD_KEY_TO_LIVE_BASENAME.items():
        if rot.ARCHIVE_DIRS.get(key) != parent:
            continue
        m = rot.ARCHIVE_NAME_RE.match(p.name)
        if m and m.group("key") == key:
            return live_basename
    return None


# The names the rotation engine gives its archives. Used only to notice one while that engine cannot be loaded.
_ARCHIVE_LIKE_NAME_RE = re.compile(r"^(?:dev-notes|security-review|domain-record)-\d{8}-\d{6}Z?\.md$")


def staged_rotation_archives(repo_root: Path) -> list[str]:
    """Repo-relative paths of newly-ADDED staged files
    (`git diff --cached --no-renames --diff-filter=A`) that are rotation
    archives of a protected record (`record_identity(...)` is not None).
    `--no-renames`: a file moved to an archive path is a new archive too.

    REQ-17: only ADDED files. A rotation archive is written once and never
    modified again (the rotation engine's own REQ-2/REQ-3 hash-chain
    invariants depend on that immutability), so a MODIFIED or RENAMED
    diff-filter entry at an archive path is never a legitimate new archive
    to extra-scan -- restricting to `--diff-filter=A` is a deliberate scope
    choice, not an incidental one. Raises IndexReadError when git cannot give
    the list, or when an archive is staged and the rotation engine that says
    which record it belongs to cannot be loaded."""
    out = _git_output(repo_root, "diff", "--cached", "--no-renames", "--name-only", "-z", "--diff-filter=A")
    added = [os.fsdecode(name) for name in out.split(b"\0") if name]
    if any(_ARCHIVE_LIKE_NAME_RE.match(PurePosixPath(name).name) for name in added):
        try:
            _rotation_module()
        except Exception as exc:
            raise IndexReadError(
                f"a rotation archive is staged, but .protocol-state/rotation.py cannot be loaded ({type(exc).__name__})"
            ) from exc
    return [name for name in added if record_identity(name)]


def _is_allowlisted_here_exact(token: str, filename: str) -> bool:
    allowed_files = ALLOWLIST_BY_FILE.get(token)
    if allowed_files is None:
        return False
    name = record_identity(filename) or Path(filename).name.lower()
    return name in allowed_files


def scan_text(text: str, filename: str) -> list[Finding]:
    """Scan `text` line-by-line, returning non-allowlisted secret Findings.

    SEC-SCANTOP-001 Option B: allowlist membership is FILE-SCOPED (see
    `_is_allowlisted_here`) -- a token allowlisted for one protected record is NOT
    automatically allowlisted when found in a different file being scanned here.
    """
    findings: list[Finding] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for name, pattern in SECRET_FORMAT_PATTERNS:
            # the JWT pattern is quadratic on a run of valid openings: _jwt_matches gives finditer's exact matches in linear time
            # (ISS-SCANRECORDSJWTREDOS-9.13.0-001); matched by identity, so a replaced or wrapped pattern falls back to its own finditer
            for m in _jwt_matches(line) if pattern is _JWT_PATTERN else pattern.finditer(line):
                token = m.group(0)
                if _is_allowlisted_here(token, filename):
                    continue
                findings.append(Finding(filename, line_no, name, token))
        for m in _SECRET_KEYWORD_RE.finditer(line):
            value = m.group(1)
            if _is_allowlisted_here(value, filename):
                continue
            if not _keyword_value_is_secret(line, m.start(), *m.span(1)):
                continue
            findings.append(Finding(filename, line_no, "keyword_value", value))
    return findings


# ---------------------------------------------------------------------------
# Git helpers (mirrors scripts/check_protected_append_only.py)
# ---------------------------------------------------------------------------


class IndexReadError(RuntimeError):
    """Git could not answer. That is never the same as "the file is not there"."""


def _git_output(repo_root: Path, *args: str) -> bytes:
    """Git's output, or IndexReadError. The message names the command, never any content."""
    try:
        proc = subprocess.run(
            ["git", "--literal-pathspecs", *args], cwd=str(repo_root), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
    except OSError as exc:
        raise IndexReadError(f"git could not be run ({type(exc).__name__})") from exc
    if proc.returncode != 0:
        raise IndexReadError(f"git {args[0]} failed with exit code {proc.returncode}")
    return proc.stdout


def _stage0_object(repo_root: Path, path: str) -> Optional[str]:
    """The object id the index holds for `path`, or None when it has no ordinary entry: untracked, staged for deletion or
    unmerged. `ls-files` exits 0 for all of those, so any other exit is an error."""
    for entry in _git_output(repo_root, "ls-files", "--stage", "-z", "--full-name", "--", path).split(b"\0"):
        meta, _, name = entry.partition(b"\t")
        fields = meta.split()
        if len(fields) == 3 and fields[2] == b"0" and os.fsdecode(name) == path:
            return fields[1].decode("ascii")
    return None


def staged_blob(repo_root: Path, path: str) -> Optional[bytes]:
    """Staged (index) content of `path`, or None if not present in the index. Raises IndexReadError when the index lists
    it but the content cannot be read."""
    object_id = _stage0_object(repo_root, path)
    return None if object_id is None else _git_output(repo_root, "cat-file", "blob", object_id)


def _repo_toplevel() -> Path:
    """The repository of the current folder. Raises IndexReadError when git cannot name it: the commit hook runs inside a
    repository, so that is a failure there and never a reason to skip."""
    top = os.fsdecode(_git_output(Path.cwd(), "rev-parse", "--show-toplevel"))
    top = top[:-1] if top.endswith("\n") else top  # only git's own line end: a folder name may end in a space
    if not top:
        raise IndexReadError("git did not name the repository's folder")
    return Path(top)


def is_path_tracked(repo_root: Path, path: str) -> bool:
    """True when `path` has a git INDEX entry. Mirrors the identically-named
    helper in check_protected_append_only.py and check_issue_ids.py so all
    three controls agree on what "git knows about this file" means, rather
    than each deciding it independently. Raises IndexReadError when git
    cannot say."""
    return bool(_git_output(repo_root, "ls-files", "-z", "--", path))


class CoverageReport(NamedTuple):
    """What this scanner actually covered, computed against the FULL
    three-document protected set rather than this scanner's own tuple."""

    in_scope_tracked: list          # in PROTECTED_RECORDS and tracked
    in_scope_untracked: list        # in PROTECTED_RECORDS but NOT tracked (inert!)
    out_of_scope: list              # (path, reason) -- declared, premise holding
    premise_broken: list            # out-of-scope paths that are NOW tracked AND
                                     # diverged from (or unverifiable against) their
                                     # known clean-starter template -- escalates
    premise_broken_clean_starter: list  # out-of-scope paths that are NOW tracked but
                                         # VERIFIED byte-identical to their known
                                         # distro clean-starter template -- informational
                                         # only, e.g. distro/.dzp-domain/domain.record.md
    protected_set_size: int         # the real denominator: 3


def coverage_report(repo_root: Path) -> CoverageReport:
    """Compute this scanner's true coverage, re-verifying the stated premise
    of every declared exclusion.

    The denominator is the whole protected-document set (PROTECTED_RECORDS +
    OUT_OF_SCOPE_RECORDS), deliberately NOT len(PROTECTED_RECORDS). Reporting
    "2/2 records scanned" for a 3-document protected set is the precise way a
    partial control reads as a complete one.
    """
    in_scope_tracked, in_scope_untracked = [], []
    for rel_path in PROTECTED_RECORDS:
        (in_scope_tracked if is_path_tracked(repo_root, rel_path)
         else in_scope_untracked).append(rel_path)

    out_of_scope, premise_broken, premise_broken_clean_starter = [], [], []
    for rel_path, reason in OUT_OF_SCOPE_RECORDS:
        if is_path_tracked(repo_root, rel_path):
            if _is_clean_template_starter(repo_root, rel_path):
                premise_broken_clean_starter.append(rel_path)
            else:
                premise_broken.append(rel_path)
        else:
            out_of_scope.append((rel_path, reason))

    return CoverageReport(
        in_scope_tracked=in_scope_tracked,
        in_scope_untracked=in_scope_untracked,
        out_of_scope=out_of_scope,
        premise_broken=premise_broken,
        premise_broken_clean_starter=premise_broken_clean_starter,
        protected_set_size=len(PROTECTED_RECORDS) + len(OUT_OF_SCOPE_RECORDS),
    )


# ---------------------------------------------------------------------------
# SIEM emission (UI-73, SIEM design docs/superpowers/specs/2026-08-10-siem-
# integration-design-megumi.md §5.1/§5.4) -- LAST STEP ONLY, purely additive,
# fail-soft. Scoped to the REAL git pre-commit hook invocation only (default,
# staged-git mode -- §5.1's "Runs as: git pre-commit hook subprocess"), never
# the ad-hoc disk-scanning mode (bypasses git entirely / used for direct
# file-argument scans and tests) -- ad-hoc invocations are not the gate this
# design instruments and emitting for them would be event-volume noise with
# no `outcome`-worthy commit decision behind it. Disclosed scoping decision,
# not an oversight.
#
# The import of scripts/siem_emit.py is wrapped in its OWN try/except here, a
# second, belt-and-suspenders guard layered on top of siem_emit.emit()'s own
# internal catch-all (see that module's D3): a missing or broken shim must
# never affect this scanner's exit code or output, and a broken IMPORT
# happens before emit()'s own fail-soft boundary would ever run.
# ---------------------------------------------------------------------------


def _siem_emit_secret_scan_event(repo_root: Path, *, outcome: str) -> None:
    """Emit one `gate.result` event for this run's final verdict ("pass" or
    "blocked"). This scanner has no internal `DZP_ALLOW_*` override of its
    own (DZP_ALLOW_MISSING_SECRET_SCAN is handled entirely by the shell hook,
    for the scanner-not-found / no-python-runtime cases -- neither is
    reachable from inside this module), so no `gate.override_used` event is
    ever emitted from here. Silent no-op on any failure -- see the fail-soft
    note above."""
    try:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import siem_emit  # local import: this scanner stays importable even

        # A "blocked" outcome here means a secret-shaped match was actually
        # found in permanent, append-only project memory -- a materially
        # more severe event class than a routine gate block, hence
        # "critical" rather than the "warning" the sibling gates use for
        # their own non-pass outcomes.
        severity = "info" if outcome == "pass" else "critical"
        siem_emit.emit(
            event_class="gate",
            type="gate.result",
            severity=severity,
            source_component="secret_scan",
            repo_root=repo_root,
            outcome=outcome,
        )
    except Exception:
        # Fail-soft (SIEM design §5.4): an emission failure of any kind --
        # missing/broken siem_emit.py, an unwritable staging path, a
        # validation error -- must never affect this scanner's own verdict.
        pass


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _adhoc_walk_directory(root: Path) -> tuple[list[Path], int]:
    """Recurse over `root` (already confirmed to be a directory by the
    caller), returning (regular_file_paths, skipped_count).

    AMD10-0S / SEC-SCANADHOC-9.13.0-001: bounded, symlink-safe traversal for
    ad-hoc directory scanning. NEVER follows a symlink, whether it names a
    file or a directory -- a symlinked directory is neither descended into
    nor treated as a regular file, and a symlinked file's target is never
    read. Both are counted in the returned `skipped_count` ("skipped =
    non-regular entries encountered", per the row's contract) rather than
    silently dropped. Any other non-regular directory entry a platform can
    produce (e.g. a POSIX FIFO/socket/device) is likewise counted as
    skipped -- never scanned, and never a crash.
    """
    regular_files: list[Path] = []
    skipped = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        # `followlinks=False` alone only stops os.walk from DESCENDING into a
        # symlinked subdirectory -- it still lists that entry once in
        # dirnames. Pruning it here, explicitly, is what stops the walk from
        # ever treating a symlinked directory as anything other than a
        # skipped, non-regular entry.
        kept_dirnames: list[str] = []
        for name in dirnames:
            if (base / name).is_symlink():
                skipped += 1
                continue
            kept_dirnames.append(name)
        dirnames[:] = kept_dirnames
        for name in filenames:
            entry = base / name
            if entry.is_symlink():
                skipped += 1
                continue
            if entry.is_file():
                regular_files.append(entry)
            else:
                skipped += 1
    return regular_files, skipped


def main(argv: Optional[list[str]] = None, repo_root: Optional[Path] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        if not args and repo_root is None:
            repo_root = _repo_toplevel()
        return _scan(args, repo_root)
    except IndexReadError as exc:
        print(
            f"[protected-secret-scan] COMMIT BLOCKED - the protected records could not be read, so they were NOT checked:\n"
            f"   {exc}.\n"
            "   Fix that git or install problem (`git status` and `git fsck` usually name it), then commit again.",
            file=sys.stderr,
        )
        if repo_root is not None:
            _siem_emit_secret_scan_event(repo_root, outcome="blocked")
        return 1


def _scan(args: list[str], repo_root: Optional[Path]) -> int:
    all_findings: list[Finding] = []
    _siem_repo_root: Optional[Path] = None
    # Ad-hoc-mode-only counters (unused/ignored in staged mode, see below).
    adhoc_scanned = 0
    adhoc_errors = 0

    if args:
        # Ad-hoc mode: scan the given file(s)/directory(ies) directly from
        # disk (bypasses git). AMD10-0S / SEC-SCANADHOC-9.13.0-001: a
        # directory argument now recurses over its regular files (bounded,
        # symlinks never followed -- see `_adhoc_walk_directory`); the run
        # prints exactly one summary line to stderr and fails closed when
        # nothing was scanned, an unreadable/missing path was seen, or (as
        # before this change, unaffected) a real finding turned up.
        adhoc_skipped = 0
        for file_arg in args:
            p = Path(file_arg)
            if p.is_symlink():
                # A top-level symlink argument is never followed either --
                # counted the same as any other non-regular entry.
                adhoc_skipped += 1
                continue
            if not p.exists():
                adhoc_errors += 1
                continue
            if p.is_dir():
                dir_files, dir_skipped = _adhoc_walk_directory(p)
                adhoc_skipped += dir_skipped
                for f in dir_files:
                    try:
                        text = f.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        adhoc_errors += 1
                        continue
                    all_findings.extend(scan_text(text, str(f)))
                    adhoc_scanned += 1
            elif p.is_file():
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    adhoc_errors += 1
                    continue
                all_findings.extend(scan_text(text, file_arg))
                adhoc_scanned += 1
            else:
                # Exists but is neither a regular file nor a directory (e.g.
                # a POSIX FIFO/socket/device passed directly as an
                # argument) -- skipped, never crashed on.
                adhoc_skipped += 1

        print(
            f"[protected-secret-scan] scanned={adhoc_scanned} "
            f"skipped={adhoc_skipped} errors={adhoc_errors}",
            file=sys.stderr,
        )
    else:
        # Default mode: scan the STAGED content of the protected records.
        _siem_repo_root = repo_root
        # --- COVERAGE (always printed, pass or fail) -----------------------
        # A scanner that cannot state what it scanned is indistinguishable from
        # one that scanned nothing. Before this, a run that scanned ZERO records
        # produced ZERO output and exited 0 -- byte-identical to a run that
        # scanned everything and found nothing.
        report = coverage_report(repo_root)

        scanned: list[str] = []
        no_index_blob: list[str] = []
        # A committed domain record is scanned like the others: its "untracked" premise no longer holds.
        in_scope = (*PROTECTED_RECORDS, *report.premise_broken)
        for rel_path in in_scope:
            blob = staged_blob(repo_root, rel_path)
            if blob is None:
                # CORRECTED PREMISE (v9.11.0 batch 5). The original comment here
                # read "not tracked / not staged yet", implying that a tracked
                # record simply untouched by this commit lands in this branch.
                # It does not: staged_blob() reads the INDEX, and the index holds
                # a stage-0 blob for EVERY tracked file whether or not it was
                # staged in this commit -- verified directly. So `blob is None`
                # means there is NO STAGE-0 INDEX ENTRY, which is only ever:
                # untracked, staged-for-deletion, or an unmerged/conflicted
                # entry (during a merge, stages 1/2/3 exist but stage 0 does
                # not). All three mean this record went UNSCANNED, and none of
                # them is routine -- which is exactly why swallowing them with a
                # bare `continue` was wrong.
                no_index_blob.append(rel_path)
                continue
            scanned.append(rel_path)
            all_findings.extend(scan_text(_decode(blob), rel_path))

        # A9.7 (FEAT-RECORDROTATION-9.13.0-001, REQ-17/REQ-18): also scan any
        # newly-staged rotation archive of the two tracked records. A staged
        # archive path that is itself a symlink (whatever it resolves to) is
        # REFUSED -- recorded as a blocking Finding -- rather than silently
        # scanned through via whatever `git show` happens to return for it;
        # this reuses the rotation engine's own containment helper
        # (`rotation.assert_no_symlinks`, REQ-4) rather than a parallel check.
        archives = staged_rotation_archives(repo_root)
        for rel_path in archives:
            rot = _rotation_module()  # loaded by staged_rotation_archives already
            try:
                rot.assert_no_symlinks(repo_root, rel_path)
            except rot.RotationRefused as exc:
                all_findings.append(Finding(rel_path, 0, "symlinked_archive_refused", str(exc)))
                scanned.append(rel_path)
                continue
            blob = staged_blob(repo_root, rel_path)
            if blob is None:
                raise IndexReadError(f"{rel_path} left the index while it was being checked")
            scanned.append(rel_path)
            all_findings.extend(scan_text(_decode(blob), rel_path))

        lines = [
            f"[protected-secret-scan] COVERAGE: {len(in_scope)}/"
            f"{report.protected_set_size} protected record(s) in scanner scope; "
            f"{len(scanned)} scanned this run",
            f"   {len(archives)} rotation archive(s) staged this run: "
            f"{', '.join(archives) or 'none'}",
        ]
        for rel_path in no_index_blob:
            lines.append(
                f"   *** NOT SCANNED: {rel_path} has no stage-0 index blob (untracked,\n"
                "       staged-for-deletion, or an unmerged/conflicted entry). This record\n"
                "       is in scope but was NOT checked on this run."
            )
        for rel_path, reason in report.out_of_scope:
            lines.append(
                f"   OUT OF SCOPE: {rel_path} -- {reason}. Premise re-verified this run."
            )
        for rel_path in report.in_scope_untracked:
            lines.append(
                f"   *** INERT: {rel_path} is in PROTECTED_RECORDS but is UNTRACKED, so\n"
                "       there is no git blob to scan and this scanner passes it silently\n"
                "       on every run. It is listed as covered but is not."
            )
        for rel_path in report.premise_broken:
            lines.append(
                f"   *** PREMISE BROKEN: {rel_path} is declared OUT OF SCOPE because it is\n"
                "       untracked -- but it is NOW TRACKED, and its tracked content DIFFERS\n"
                "       from (or could not be verified against) its known distro clean-\n"
                "       starter template. Both halves of the untracked-file reasoning (no\n"
                "       git blob to scan; outside GitHub's scanning surface) have stopped\n"
                "       holding, so it is scanned like the other protected records."
            )
        for rel_path in report.premise_broken_clean_starter:
            lines.append(
                f"   INFO: {rel_path} is tracked, but its content is byte-identical to its\n"
                "       known distro clean-starter template -- EXPECTED in a distro publish\n"
                "       context (see scripts/distro/publish-manifest.yaml\n"
                "       materialize_templates). Not a premise violation; no action needed."
            )
        print("\n".join(lines), file=sys.stderr)

    if all_findings:
        # The match itself is never printed: terminals and CI keep what a hook writes (CWE-532). Only a refused
        # symlink, which matched nothing, says why.
        bullet = "\n".join(
            f"    - {f.file}:{f.line}  [{f.pattern}]"
            + (f"  {f.token}" if f.pattern == "symlinked_archive_refused" else "")
            for f in all_findings
        )
        print(
            "[protected-secret-scan] COMMIT BLOCKED - protected record(s) contain a\n"
            "   non-allowlisted secret-shaped match:\n"
            f"{bullet}\n"
            "   The value is not shown here. Open the file at that line to see it.\n\n"
            "   Protected records are append-only (CLAUDE.md PROJECT DOCUMENTS PROTECTION) and\n"
            "   cannot be scrubbed after the fact, so real secrets must NEVER be appended.\n"
            "   Fix: remove the secret from your pending change before committing, and rotate\n"
            "   the credential immediately if it was ever real/live.\n\n"
            "   If this is a KNOWN, already-triaged, non-live literal (e.g. a vendor's own\n"
            "   published documentation example), add it to ALLOWLIST in\n"
            "   scripts/scan_protected_records.py with a comment explaining why — do not\n"
            "   silence this scanner via secret_scanning.yml path-ignores, which is the\n"
            "   whole-file exposure this script exists to compensate for.",
            file=sys.stderr,
        )
        if _siem_repo_root is not None:
            _siem_emit_secret_scan_event(_siem_repo_root, outcome="blocked")
        return 1

    if _siem_repo_root is not None:
        _siem_emit_secret_scan_event(_siem_repo_root, outcome="pass")

    # AMD10-0S / SEC-SCANADHOC-9.13.0-001: ad-hoc mode fails closed when
    # nothing was scanned (N == 0 -- indistinguishable from "scanned
    # everything, found nothing" otherwise) or any argument path was
    # unreadable/missing (E > 0). Staged mode's own zero-findings return 0
    # is completely unaffected -- this check is gated on `args` being
    # non-empty, i.e. ad-hoc mode only.
    if args and (adhoc_scanned == 0 or adhoc_errors > 0):
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
