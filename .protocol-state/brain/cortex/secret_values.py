"""Is the value after a watched word (`password: ...`) a real credential or a placeholder?

One set of rules for the two secret checks: `cortex/ingest.py` (what may enter the Cortex index) and
`scripts/scan_protected_records.py` (what may be committed in a protected record). Two copies would
drift apart, so both load this file (ISS-INGESTFALSEPOS-9.13.1-P3-001).

STANDARD LIBRARY ONLY, and no import from the `cortex` package: the commit hook loads this file by its path, and must never
pull in the Cortex engine or its packages. Comments below that say "this scanner" are from the record scanner, where these
rules lived until v9.13.1.
"""

from __future__ import annotations

import re

_PLACEHOLDER_WORDS = {
    "your", "example", "changeme", "change-me", "placeholder", "redacted",
    "tbd", "todo", "dummy", "none", "null", "xxx", "sample",
}

# SEC-DZPUP-9.9.4-010/-005 RECONCILIATION (v9.9.5, Sukuna + Megumi): the original
# -005 remediation added type-annotation words ("string", "number", "boolean", ...)
# directly to _PLACEHOLDER_WORDS above, which is SUBSTRING-matched (`word in low`,
# below). That masks any value merely CONTAINING one of those words -- e.g.
# `password: correcthorse_string_x9` -- a real detection weakening. When the sibling
# detector (cortex/ingest.py) hit the identical false-positive class (type-annotation
# prose such as `Token: String`), Megumi explicitly REJECTED the substring-word
# approach and ruled a BOUNDED, exact/regex closed-vocabulary recognizer instead
# (SEC-DZPUP-9.9.4-010). This scanner now uses the SAME closed-vocab set, matched
# via fullmatch only (cannot widen the substring-match surface). The two detectors
# had diverged -- one fixed with the safe approach, one with the unsafe one; this
# closes that gap. See tests/test_type_annotation_vocab_parity.py for the drift guard.
_TYPE_ANNOTATION_TOKENS = {
    "string", "number", "boolean", "any", "unknown", "void", "object",
    "undefined", "null", "bigint", "symbol", "never", "date",
    "array", "record", "map", "set", "buffer",
    "encryptedstring",
}
_TYPE_ANNOTATION_RE = re.compile(
    r"^(?:" + "|".join(sorted(_TYPE_ANNOTATION_TOKENS, key=len, reverse=True)) + r")(\[\])?$",
    re.IGNORECASE,
)

# SEC-DZPUP-9.9.4-006: a bare semver / package-version token (optionally
# caret/tilde-ranged, e.g. `^9.0.2`, `~1.2.3`, `2.0.0-beta.1`) is never a
# credential -- generalizes past a single literal to any `<keyword-suffix>: <semver>`
# line the permissive keyword regex matches (the keyword side is intentionally NOT
# tightened -- see Megumi's ruling: fix is value-side only).
#
# SEC-001 (Toji audit 2026-07-11, MEDIUM, CWE-184): the prior recognizer treated
# the ENTIRE pre-release/build suffix as a single flat blob capped at 24 broad
# alphanumeric/punctuation characters (`[0-9A-Za-z.+-]{1,24}`). Two adversarial
# gaps followed from that: (1) a value shaped `N.N.N-<up to 24 chars of entropy>`
# fullmatched and was masked as a safe placeholder outright, and (2) even a
# tighter per-suffix cap could be defeated by splitting a longer secret across
# several short DOT-JOINED identifiers (each individually short, jointly long),
# since the old pattern never inspected identifier boundaries at all.
#
# Fix: STRUCTURAL SemVer 2.0.0 grammar validation (`_is_structural_semver`,
# below) that parses the pre-release/build components into their true
# dot-separated identifiers per semver.org (ASCII alphanumerics + hyphen only;
# numeric identifiers carry no leading zero), PLUS an ENTROPY-SENSITIVE
# fallback (`_is_high_entropy_semver_identifier`) applied to EACH identifier
# individually -- so a structurally-valid-but-disguised-secret identifier is
# rejected even when the overall suffix length would have passed the old flat
# cap, and splitting a secret across multiple short identifiers no longer
# helps (each one is still evaluated on its own). SECRET_FORMAT_PATTERNS
# (provider-format scanning) is completely independent of this value-side
# logic and continues to run unconditionally over every line regardless of
# this recognizer's verdict.
_SEMVER_IDENTIFIER_CHARS_RE = re.compile(r"^[0-9A-Za-z-]+$")

# Per-identifier length ceiling. Real-world semver pre-release/build identifiers
# (beta, rc1, alpha2, SNAPSHOT, build, ISO-date stamps like 20260315, short
# git-sha fragments) are comfortably under this; an identifier longer than this
# reads as disguised high-entropy secret material rather than a hand-written
# version qualifier. Scoped to a SINGLE identifier (not the whole suffix, unlike
# the flat cap this replaces) so an attacker cannot defeat it by splitting a
# long secret across several dot-joined short identifiers.
_MAX_SEMVER_IDENTIFIER_LEN = 16

# SEC-DZPUP-9.9.5-SEMVER-CORE-001 (P1, CWE-184, Megumi Tier-3 FINAL adversarial
# pass): the MAJOR/MINOR/PATCH core groups were originally `(?:0|[1-9]\d*)` --
# LENGTH-UNBOUNDED. A value like `1.99999999999999999999999999999999999999999999.1`
# (a 46-digit minor field, ~153 bits of attacker-controlled entropy) fullmatched
# with zero scrutiny: the entropy accounting only ever inspected `pre`/`build`,
# never the core X.Y.Z text itself, and no suffix was even required to exploit
# it. Each core field is now named (`major`/`minor`/`patch`) AND structurally
# capped at 1-8 digits (`0|[1-9]\d{0,7}`), mirroring the existing 8-digit
# suffix-date ceiling (`_MAX_SAFE_NUMERIC_IDENTIFIER_LEN`) -- this closes the
# unbounded-length attack outright, at the grammar level, before any entropy
# accounting even runs. See `_is_structural_semver` for how each field's
# (now-bounded) length is folded into the SAME unified entropy budget as the
# prerelease/build suffix, closing the residual "chain 3 within-cap
# date-shaped core fields" variant that a per-field structural cap alone
# cannot catch.
_SEMVER_FULL_RE = re.compile(
    r"^[\^~]?"
    r"(?P<major>0|[1-9]\d{0,7})\."
    r"(?P<minor>0|[1-9]\d{0,7})\."
    r"(?P<patch>0|[1-9]\d{0,7})"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?"
    r"(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)


# SEC-DZPUP-9.9.5-SEMVER-MONOCASE-001 (P2, CWE-184, Megumi Tier-3 re-review of
# SEC-001): the original entropy fallback ONLY rejected an identifier that (a)
# exceeded `_MAX_SEMVER_IDENTIFIER_LEN` outright, or (b) mixed ALL THREE
# character classes (upper+lower+digit) simultaneously. That left every
# 1-of-3 or 2-of-3-class identifier at or under the cap completely unguarded --
# and those are the MOST common real secret encodings: monocase lowercase hex
# (`9f8e7d6c5b4a3210`), monocase uppercase base32/TOTP secrets
# (`JBSWY3DPEHPK3PX`), and long plain-decimal blobs (`1234567890123456`) all
# sailed through as "placeholders" at exactly 15-16 chars (Megumi's confirmed
# reproducers).
#
# Two additional, narrowly-scoped rules close this without reopening false
# positives on the real qualifiers this scanner exists to leave alone -- the
# false-positive/false-negative boundary is reasoned explicitly below rather
# than just moving the cap:
#
#   1. Plain-decimal (all-digit) identifiers get their OWN, SHORTER safe
#      length ceiling (`_MAX_SAFE_NUMERIC_IDENTIFIER_LEN` = 8), not the
#      general 16-char one. Real numeric pre-release/build identifiers are
#      bare single digits (`rc.1`) or 8-digit ISO date stamps
#      (`+build.20260315`) -- comfortably <= 8 digits. A 9-16 digit run is far
#      more likely to be disguised numeric secret entropy (the
#      `1234567890123456` reproducer) than a legitimate version identifier, so
#      it is rejected even though it is well under the general 16-char
#      ceiling. This is the tricky boundary Megumi called out directly: an
#      8-digit date passes, a 16-digit blob does not.
#   2. A small, explicit ALLOWLIST of conventional word-qualifiers (alpha,
#      beta, rc, dev, snapshot, final, pre, release) is exempted from length
#      scrutiny entirely, matched case-insensitively so `RELEASE`/`SNAPSHOT`
#      and `release`/`snapshot` are both recognized -- this is exactly the
#      vocabulary real version strings use.
#   3. Anything else that reaches this point -- NOT all-digit, NOT an
#      allowlisted qualifier word, and mixing only 1 or 2 character classes --
#      is flagged once it reaches `_MIN_MONOCASE_ENTROPY_LEN` (10) chars.
#      Below that length it is treated as a plausible short qualifier or hash
#      fragment (e.g. a 6-7 char git-sha build-metadata fragment, or `beta2`);
#      at or above it, no legitimate hand-written version qualifier is this
#      long, so it reads as disguised secret material (monocase hex/base32/
#      random-string secrets are routinely >=10 chars). The existing 3-class
#      full-mix rule still applies with NO minimum length, since mixing all
#      three classes is never a plausible short qualifier at any length.
_SAFE_SEMVER_QUALIFIERS: frozenset[str] = frozenset({
    "alpha", "beta", "rc", "dev", "snapshot", "final", "pre", "release", "build",
})
_MAX_SAFE_NUMERIC_IDENTIFIER_LEN = 8
_MIN_MONOCASE_ENTROPY_LEN = 10


def _is_high_entropy_semver_identifier(ident: str) -> bool:
    """True when a single dot-separated SemVer pre-release/build identifier
    looks more like disguised high-entropy secret material than a hand-written
    version qualifier. See the module-level comment above this function for
    the full false-positive/false-negative boundary reasoning.
    """
    if len(ident) > _MAX_SEMVER_IDENTIFIER_LEN:
        return True
    if ident.lower() in _SAFE_SEMVER_QUALIFIERS:
        return False
    if ident.isdigit():
        return len(ident) > _MAX_SAFE_NUMERIC_IDENTIFIER_LEN
    has_upper = any(c.isupper() for c in ident)
    has_lower = any(c.islower() for c in ident)
    has_digit = any(c.isdigit() for c in ident)
    if has_upper and has_lower and has_digit:
        return True
    # Monocase / 2-of-3-class fallback (SEC-DZPUP-9.9.5-SEMVER-MONOCASE-001):
    # catches monocase hex, monocase base32, and other 1-2-class identifiers
    # that are too long to be a plausible hand-written qualifier.
    return len(ident) >= _MIN_MONOCASE_ENTROPY_LEN


# SEC-DZPUP-9.9.5-SEMVER-CHAIN-001 (P1, CWE-184, Megumi Tier-3 adversarial
# re-attack on SEC-DZPUP-9.9.5-SEMVER-MONOCASE-001): per-identifier floors
# alone cannot bound ADDITIVE entropy -- an attacker simply adds MORE
# sub-floor identifiers (e.g. three 9-char monocase segments, each safely
# under the 10-char monocase floor and the 8-char numeric floor) to smuggle
# an arbitrarily large amount of entropy through, split across as many
# dot-joined identifiers as needed. Confirmed reproducer:
# `1.2.3-abcdefghi.jklmnopqr.stuvwxyz1` (27 chars / ~139 bits) fullmatched
# every per-identifier rule and was masked as safe. This is the exact
# "split-across-dots" attack class Toji's original SEC-001 finding named,
# now defeated via chaining rather than a single long identifier.
#
# SEC-DZPUP-9.9.5-SEMVER-DIGITCHAIN-001 (P1) + SEC-DZPUP-9.9.5-SEMVER-
# DUALCOMPONENT-001 (P3), Megumi Tier-3 FINAL adversarial pass: the first
# attempt at this fix (a per-COMPONENT aggregate, prerelease and build
# checked SEPARATELY, each against its own budget, with all-digit
# identifiers <= 8 chars unconditionally excluded from the sum) still had two
# holes. (1) DIGITCHAIN: the digit exclusion had NO cap on how many <=8-digit
# segments were chained -- `12345678.23456789.34567890` (24 digits / ~48
# bits) summed to a DIGITCHAIN aggregate of 0 and was masked as safe. (2)
# DUALCOMPONENT: budgeting prerelease and build independently at 16 each
# gives an effective 32 combined -- structurally unsound even though the
# specific reproducer supplied for this hole happened to already be caught
# by a DIFFERENT, unrelated per-identifier rule (the 10-char monocase floor).
#
# After three rounds of finding adjacent bypasses in a per-identifier /
# per-component design, this closes the WHOLE class with ONE structural
# invariant instead of patching another corner:
#
#   A) ONE combined budget over the WHOLE value's suffix content -- prerelease
#      and build-metadata are summed into a SINGLE total and compared ONCE
#      (see `_is_structural_semver`). Closes DUALCOMPONENT unconditionally:
#      there is no longer any per-component ceiling to split entropy across.
#   B) The unconditional short-digit exclusion is REMOVED entirely from the
#      aggregate. ALL non-qualifier identifiers now count their FULL length
#      toward the combined total, whether alnum OR pure-digit. The ONLY
#      zero-cost tokens are the 9-word qualifier allowlist below (`alpha`,
#      `beta`, `rc`, `dev`, `snapshot`, `final`, `pre`, `release`, `build`) --
#      a fixed, non-attacker-controlled dictionary, so repeating any of them
#      contributes 0 no matter how many times or where they are interleaved.
#      This closes DIGITCHAIN: chaining N <=8-digit segments now sums to
#      N * (segment length), not 0 * N.
#
#      Per-identifier rules are UNCHANGED and still gate independently
#      (16-char absolute cap, qualifier allowlist, 8-char digit ceiling,
#      3-class mix, 10-char monocase) -- the combined budget is an ADDITIONAL
#      structural ceiling layered on top, not a replacement. An identifier
#      must pass BOTH its own per-identifier rule AND not push the combined
#      total over budget.
#
#   C) Budget (at this point in the fix history) = 17. Only identifiers that
#      already survive EVERY per-identifier rule can reach the aggregate at
#      all, which bounds each surviving identifier to <=9 chars
#      (monocase/2-class floor) or <=8 chars (all-digit ceiling) -- a
#      3-class-mixed identifier is barred entirely, at any length, and never
#      reaches the aggregate. The worst realistic LEGIT combo this scanner
#      must not false-positive combines a bare numeric prerelease identifier
#      (`1`, 1 char) with a 7-char git-sha build fragment and an 8-digit ISO
#      date, e.g. `1.2.3-1+a1b2c3d.20260315` = 1 + 7 + 8 = 16 combined
#      non-qualifier chars (verified in test_worst_realistic_legit_combo_still_passes).
#      17 passes that 16-char worst-case legit combo (16 <= 17) while
#      strictly rejecting every required-to-flag reproducer -- three of them
#      (from the prior per-component-budget round, e.g. two chained 9-char
#      monocase segments `abcdefghi.jklmnopqr`) total EXACTLY 18 combined
#      chars, so 18 itself cannot be a safe budget value without silently
#      un-flagging those already-committed regression tests. [DOC CORRECTION,
#      Megumi Tier-3 accuracy nit, CORE-001 round: with the strict `>`
#      comparison used below, 16 would ALSO pass that same 16-char worst-case
#      combo -- 17 is the smallest value with a full +1 safety margin above
#      the known worst legit case, not "the unique integer"; both 16 and 17
#      satisfy 16 <= budget < 18. This constant has since been superseded by
#      `_SEMVER_UNIFIED_ENTROPY_BUDGET` below, which folds in core-field
#      content too -- retained here only as the historical record of this
#      round's reasoning.]
#
#   D) "No remaining channel" walkthrough (every splitting/mixing angle) as of
#      THIS round -- see `_SEMVER_UNIFIED_ENTROPY_BUDGET` below for the
#      updated, CURRENT walkthrough that also covers the core X.Y.Z fields:
#        - Cross-component (pre vs build): closed by (A) -- one shared total.
#        - Digit vs alnum: closed by (B) -- both count fully, no digit escape
#          hatch.
#        - Interleaved qualifiers: harmless BY CONSTRUCTION -- the allowlist
#          is a fixed 9-word dictionary carrying no attacker-chosen entropy,
#          so inserting extra copies of it between real segments changes
#          nothing about the SUM of those real segments' lengths (confirmed
#          by test_qualifier_interleaved_digit_chaining_is_not_masked and the
#          earlier test_qualifier_interleaved_chaining_still_flagged).
#        - Splitting into MANY tiny segments instead of few large ones: the
#          aggregate is a straight SUM over every non-qualifier identifier's
#          length regardless of how many pieces it is split into, so 20
#          segments of 1 char sum to 20 exactly like one 20-char identifier
#          would (if a 20-char single identifier could even survive the
#          per-identifier 16-char absolute cap, which it can't) -- granularity
#          of splitting does not change the total.
#        - 3-class-mixed identifiers: barred at the per-identifier stage
#          unconditionally, at ANY length, so they never reach the aggregate
#          at all and cannot be used to pack more entropy per segment.
#      (At this point in the fix history, the MAJOR.MINOR.PATCH core was NOT
#      yet part of this accounting -- that gap is SEC-DZPUP-9.9.5-SEMVER-
#      CORE-001, closed immediately below.)
#
#   Accepted P3 residual (Megumi-judged, carried forward): a SINGLE
#   monocase/2-class identifier of 8-9 chars (~40-46 bits) or an 8-char
#   all-digit identifier still passes on its own. Tightening further risks
#   false-positiving legitimate 7-8 char git-sha build fragments; left as an
#   accepted residual rather than chased into a false-positive. Any genuine
#   false positive can be resolved by adding the specific literal to
#   `ALLOWLIST` or a new word to `_SAFE_SEMVER_QUALIFIERS` if it turns out to
#   be a common convention.

# SEC-DZPUP-9.9.5-SEMVER-CORE-001 (P1, CWE-184, Megumi Tier-3 FINAL adversarial
# pass): the MAJOR.MINOR.PATCH core was NEVER part of the entropy accounting
# above -- only `pre`/`build` were ever inspected. Combined with the
# then-unbounded core-field regex, this reopened the split-across-dots class
# via a channel none of the three prior fixes (CHAIN-001, DIGITCHAIN-001,
# DUALCOMPONENT-001) had ever touched: `1.99999999999999999999999999999999999999999999.1`
# (46-digit minor, ~153 bits) needed no suffix at all.
#
# This is the definitive, structurally-complete close: EVERY attacker-
# controllable character in the value is now bounded under ONE accounting.
#
#   E) The regex-level fix above (`_SEMVER_FULL_RE`, `major`/`minor`/`patch`
#      capped at 1-8 digits each, mirroring `_MAX_SAFE_NUMERIC_IDENTIFIER_LEN`)
#      closes the truly-unbounded attack at the syntax level: a core field
#      over 8 digits fails to match `_SEMVER_FULL_RE` at all, so
#      `_is_structural_semver` returns False immediately, before any entropy
#      accounting runs.
#
#   F) The residual, WITHIN-CAP attack -- chaining multiple <=8-digit
#      date-shaped core fields (the grammar allows exactly 3 core fields, no
#      more, so this is inherently bounded to 3 segments, unlike the
#      arbitrary-length suffix dot-chains) -- is closed by folding EACH core
#      field's length into the SAME unified budget as the suffix, with NO
#      special "date exemption" for core fields (core fields are always
#      purely numeric by grammar -- there is no qualifier-word concept to
#      exempt, and giving even ONE core field a full exemption was found,
#      during design, to make a 3-field date-chain attack (16 non-exempt
#      chars with one exemption) total LESS than the worst realistic legit
#      suffix combo (18-19 combined) -- i.e. any exemption would make the
#      attack look SAFER than a legitimate value, which is backwards. No
#      exemption at all is both simpler and strictly safer here).
#
#   G) Unified budget = 19 (`_SEMVER_UNIFIED_ENTROPY_BUDGET`, replacing the
#      suffix-only `_SEMVER_COMBINED_ENTROPY_BUDGET` above). Derivation:
#        - Every core field is ALWAYS present (major, minor, patch), each
#          contributing its full (now <=8-digit-capped) length with no
#          exemption. The theoretical MINIMUM core contribution is 3 (three
#          single-digit fields, e.g. `1.2.3` or `9.9.5`); CalVer contributes
#          more from its one genuinely long field (e.g. `20260711.1.0` =
#          8 + 1 + 1 = 10) but that is STILL comfortably low because only ONE
#          field is ever realistically long in a real version string.
#        - The worst realistic LEGIT combo, now with core folded in:
#          `1.2.3-1+a1b2c3d.20260315` = core (1+1+1=3) + suffix (1+7+8=16)
#          = 19 combined (verified in test_worst_realistic_legit_combo_still_passes,
#          which is retained UNCHANGED from the prior round and must still
#          pass). This is the binding LEGIT case: budget must be >= 19.
#        - The binding ATTACK case is the 3-field date-shaped core chain,
#          `20260711.20260711.20260711` (no suffix): core = 8+8+8 = 24
#          combined, comfortably clearing 19 (verified in
#          test_chained_date_shaped_cores_is_not_masked). Every other
#          adversarial reproducer from prior rounds, now with core folded in,
#          lands at 21-39 combined (each +3 over its prior suffix-only total,
#          from the `1.2.3` core in those fixtures) -- all comfortably clear
#          of 19 too.
#        - 19 is therefore the MINIMUM sufficient value: it exactly passes
#          the known worst legit combo with zero slack, while every
#          required-to-flag reproducer clears it by a margin of 2 (the
#          closest, the 3-field core chain re-run at exactly 21 in an
#          equivalent construction) up to 20. Raising the budget above 19
#          would only widen the gap the wrong way (more attacker entropy
#          tolerated); lowering it below 19 would false-positive the known
#          worst legit combo. Accepted residual: a 2-field date-chain in the
#          core alone (e.g. `20260711.20260711.1` = 8+8+1 = 17 combined) is
#          NOT explicitly required to be flagged by any test and still
#          passes at 17 <= 19 -- tightening the budget to catch it would
#          break the 19-combined legit worst case, so (mirroring the
#          established single-identifier P3 residual above) this is an
#          accepted residual rather than a chased false-positive.
_SEMVER_UNIFIED_ENTROPY_BUDGET = 19


def _entropy_bearing_length(raw: str) -> int:
    """Sum of the lengths of the "entropy-bearing" identifiers in a single
    dot-separated suffix component (prerelease OR build-metadata) -- i.e.
    every identifier EXCEPT an allowlisted qualifier word. This counts
    ALL-DIGIT identifiers at their full length too
    (SEC-DZPUP-9.9.5-SEMVER-DIGITCHAIN-001) -- there is no digit-specific
    exemption here. See the module comment above
    `_SEMVER_UNIFIED_ENTROPY_BUDGET` for the full design rationale."""
    total = 0
    for ident in raw.split("."):
        if ident.lower() in _SAFE_SEMVER_QUALIFIERS:
            continue
        total += len(ident)
    return total


def _is_structural_semver(value: str) -> bool:
    """True when `value` is a syntactically valid SemVer 2.0.0 version
    (optionally caret/tilde-ranged, e.g. npm-style `^9.0.2`) whose
    pre-release/build identifiers are ALSO not disguised high-entropy secret
    material (see `_is_high_entropy_semver_identifier`), AND whose combined
    non-qualifier content -- MAJOR + MINOR + PATCH core fields AND the
    prerelease/build suffix together -- does not exceed
    `_SEMVER_UNIFIED_ENTROPY_BUDGET` (see the module comment above that
    constant for the full "no remaining channel" proof,
    SEC-DZPUP-9.9.5-SEMVER-CORE-001).

    Structural grammar follows semver.org: MAJOR.MINOR.PATCH numeric
    components carry no leading zeroes and are each structurally capped at
    1-8 digits (`_SEMVER_FULL_RE`); an optional pre-release (`-...`) and/or
    build metadata (`+...`) component is a DOT-separated sequence of
    identifiers, each composed only of ASCII alphanumerics and hyphens;
    numeric identifiers (all-digit) must not carry a leading zero.
    """
    m = _SEMVER_FULL_RE.fullmatch(value)
    if not m:
        return False
    # SEC-DZPUP-9.9.5-SEMVER-CORE-001: fold the (now structurally-capped)
    # MAJOR/MINOR/PATCH core fields into the SAME unified total as the
    # suffix -- no per-field exemption (see rationale (F) above).
    combined_entropy = sum(len(m.group(core_group)) for core_group in ("major", "minor", "patch"))
    for group_name in ("pre", "build"):
        raw = m.group(group_name)
        if raw is None:
            continue
        for ident in raw.split("."):
            if not ident or not _SEMVER_IDENTIFIER_CHARS_RE.fullmatch(ident):
                return False
            if ident.isdigit() and len(ident) > 1 and ident[0] == "0":
                return False  # leading-zero numeric identifier: invalid per semver.org
            if _is_high_entropy_semver_identifier(ident):
                return False  # entropy-sensitive fallback: reject disguised secret entropy
        combined_entropy += _entropy_bearing_length(raw)
    # SEC-DZPUP-9.9.5-SEMVER-CORE-001 / -DIGITCHAIN-001 / -DUALCOMPONENT-001:
    # ONE unified budget across core + BOTH suffix components together
    # (checked ONCE, after everything has been accumulated), closing the
    # core-inflation, digit-chaining, and dual-component bypasses that a
    # narrower design could not bound.
    if combined_entropy > _SEMVER_UNIFIED_ENTROPY_BUDGET:
        return False
    return True


# AMD10-25-R (ISS-SCANPROSE-9.13.0-001, Megumi MF-AMD10-25-01/-03 remediation,
# 2026-09-05): a VALUE-side recognizer for a CSS custom-property / design-
# token / CLI-long-flag-shaped value -- e.g. `--void-950`, `--sem-danger`,
# `--accent-500` -- deliberately chosen over any keyword-side left-context
# exclusion, since the latter was proven to be structurally unable to
# distinguish the exact named repro (`token-by-token: --void-950`) from real
# credential shapes (`X-Api-Key:`, `--token=`, `mytoken=`) that share the
# identical keyword-preceded-by-hyphen-or-letter syntax.
#
# Grammar: a leading `--`, followed by TWO OR MORE hyphen-joined segments,
# each segment either a short all-lowercase word (2-20 chars) or a short
# all-digit run (1-4 chars, e.g. a design-scale step like "950" or "500").
# Requiring at least two segments (not just a leading `--` plus one opaque
# blob) is a deliberate, disclosed bound: it rejects a bare
# `--<high-entropy-blob>` (e.g. `--A9dJ3kLp2QwZx7T`, one segment, no internal
# hyphen) outright, and the per-segment all-lowercase-OR-all-digit
# restriction rejects any segment that mixes case or mixes letters and
# digits (the shape real disguised secrets overwhelmingly take). This is a
# narrow, disclosed heuristic, not a proof: an adversary who deliberately
# constructs a secret from ONLY lowercase-dictionary-word segments and/or
# short digit runs joined by hyphens (e.g. `--ab-cd-ef-gh`) could still slip
# through -- that residual is accepted the same way this file's existing
# placeholder/type-annotation/semver value-side recognizers accept their own
# narrow, named residuals, and is far lower-entropy than any credential this
# scanner is realistically defending against.
_DESIGN_TOKEN_SEGMENT_RE = re.compile(r"^(?:[a-z]{2,20}|[0-9]{1,4})$")


_MAX_DESIGN_TOKEN_LEN = 64


def _is_design_token_or_flag_value(value: str) -> bool:
    if not value.startswith("--") or not 3 <= len(value) <= _MAX_DESIGN_TOKEN_LEN:
        return False
    body = value[2:]
    if not body:
        return False
    segments = body.split("-")
    if len(segments) < 2:
        return False
    return all(_DESIGN_TOKEN_SEGMENT_RE.fullmatch(seg) for seg in segments)


# Punctuation that text puts around a value. Closing brackets are handled apart: one whose opening bracket is not in the
# value belongs to the text around it (`{"note": "password=..."}`, `[password=...]`) and must be removed BEFORE the
# bracket test, or it hides the value. One that is paired is part of the value.
# At the start only quotes and separators are removed: `>$...` is not a template that begins with `$`.
_QUOTES = "\"'`"
_LEADING_PUNCTUATION = _QUOTES + ",;"
_OUTER_PUNCTUATION = _LEADING_PUNCTUATION + ")}\\/"
_BRACKET_PAIRS = {"]": "[", ">": "<"}
_MAX_NUMERIC_FORM_LEN = 256  # a percentage or a version is never longer; the long-value scan does not test for either
_ESCAPE_RE = re.compile(r"\\{1,7}(?=[\"'`])")  # the backslashes of an escaped quote, as in JSON inside a string
_OPENING_QUOTE_RE = re.compile(r"\\{0,7}([\"'`])")
_PERCENTAGE_RE = re.compile(r"[0-9][0-9.,]*%")
_ESCAPED_TEMPLATE_RE = re.compile(r"\\{1,7}\$")  # `\${DB_PASS}`, as in a shell heredoc: still a name, not a value
_ASSERTION_WORDS = frozenset({"expected", "received", "actual"})


def trim_outer_punctuation(value: str) -> str:
    v = value.strip()
    v = v.rstrip(_OUTER_PUNCTUATION + "".join(c for c, opening in _BRACKET_PAIRS.items() if opening not in v))
    v = v.lstrip(_LEADING_PUNCTUATION)
    escape = _ESCAPE_RE.match(v)
    return v[escape.end() :].lstrip(_LEADING_PUNCTUATION) if escape else v


def _is_placeholder_value(value: str) -> bool:
    """True when a keyword's value is an obvious placeholder, not a real secret."""
    return _is_placeholder_trimmed(trim_outer_punctuation(value))


def _is_placeholder_trimmed(v: str) -> bool:
    """`_is_placeholder_value` for a value whose outer punctuation is already gone."""
    if not v:
        return True
    # A closing bracket still here has its opening bracket in the value (`string[]`, `Promise<string>`, `env[KEY]`).
    if v[0] in "[<{$%" or v[-1] in _BRACKET_PAIRS or _ESCAPED_TEMPLATE_RE.match(v):
        return True
    if v[-1] == "%" and len(v) <= _MAX_NUMERIC_FORM_LEN and _PERCENTAGE_RE.fullmatch(v):
        return True
    if re.fullmatch(r"[x*\-_.]{3,}", v, re.I) or re.search(r"x{4,}", v, re.I):
        return True
    # AMD10-25-R (ISS-SCANPROSE-9.13.0-001): CSS custom-property / design-
    # token / CLI-long-flag-shaped value (e.g. `--void-950`) -- see
    # _is_design_token_or_flag_value's docstring for the exact grammar and
    # its disclosed bound.
    if _is_design_token_or_flag_value(v):
        return True
    low = v.lower()
    if any(word in low for word in _PLACEHOLDER_WORDS):
        return True
    # ISS-SCANEXPECTED-9.13.1-P3-001: a test-runner message (`password: expected 'ok' to be ...`). Whole value only.
    if low in _ASSERTION_WORDS:
        return True
    # SEC-DZPUP-9.9.4-010 (reconciled): closed-vocab exact-match type-annotation
    # recognizer -- NOT folded into the substring-matched _PLACEHOLDER_WORDS above.
    if _TYPE_ANNOTATION_RE.fullmatch(v):
        return True
    # SEC-DZPUP-9.9.4-006 / SEC-001: bare semver / package-version value (see
    # _is_structural_semver comment above) -- e.g. `jsonwebtoken: ^9.0.2`.
    if len(v) <= _MAX_NUMERIC_FORM_LEN and _is_structural_semver(v):
        return True
    # SEC-DZPUP-9.9.4-007: human-written truncated example, e.g. `AKIA...`,
    # `sk_live_...`, `ghp_...`. LENGTH-CAPPED at <=16 chars before the `...`
    # (Megumi's requirement) -- an unbounded "ends in ... => safe" rule would
    # let a real, long secret dodge detection by appending `...` to itself.
    # Genuine secrets remain independently caught by SECRET_FORMAT_PATTERNS
    # above regardless of this heuristic (that check runs first, over the
    # whole line, and is untouched by this value-side placeholder logic).
    if v.endswith("...") and len(v) - 3 <= 16:
        return True
    if len(v) < 6:  # too short to be a credible secret
        return True
    # A BARE `sk_live_`/`sk_test_` prefix with no random suffix can never be a real
    # Stripe secret key -- Stripe keys always append a random suffix after the prefix
    # (see the `stripe_secret_key` FORMAT pattern above, which requires >=10 trailing
    # chars). This is what naive line-based `\S+` capture yields for engineering-log
    # prose describing a synthetic, deliberately-non-secret test token built by string
    # concatenation, e.g. `_SECRET_TOKEN = "sk_live_" + "Zz" * 12` (see dev-notes.md
    # TEST-001-RESIDUAL, v9.9.2/v9.9.3) -- the regex captures only the quoted prefix
    # literal up to the `+`, not the full expression. This is a template-fragment
    # placeholder, not a secret, and does not weaken detection of any complete,
    # suffixed Stripe key (which never matches this narrower pattern).
    if re.fullmatch(r"sk_(?:live|test)_", low):
        return True
    return False


# ISS-INGESTFALSEPOS-9.13.1-P3-001: the NAME of a secret in a cloud secret manager is not the secret. Only the name itself
# is excused, never whatever else is attached to it (`...:secret:App?password=...` is still judged).
_ARN_HEAD = r"arn:aws[a-z0-9-]{0,16}:secretsmanager:[a-z0-9*-]{0,32}:[0-9*]{0,12}:"
_ARN_NAME = r"[A-Za-z0-9/_.@*?-]{1,512}(?::[A-Za-z0-9_.-]{0,64}){0,3}"
_ARN_HEAD_AT_END_RE = re.compile(r"(?<![A-Za-z0-9])" + _ARN_HEAD + r"$")
_ARN_NAME_RE = re.compile(_ARN_NAME)
_GCP_HEAD = r"projects/[A-Za-z0-9.:-]{1,64}/secrets/"
_GCP_HEAD_AT_END_RE = re.compile(r"(?<![A-Za-z0-9])" + _GCP_HEAD + r"[A-Za-z0-9_-]{0,255}$")
_RESOURCE_NAME_RE = re.compile(
    "(?:" + _ARN_HEAD + "secret:" + _ARN_NAME + "|" + _GCP_HEAD + r"[A-Za-z0-9_-]{1,255}(?:/versions/(?:latest|[0-9]{1,9}))?)"
)
_RESOURCE_REACH = 512
_FIELD_WORDS = ("key", "secret", "password", "passwd", "token")


def _has_attached_field(value: str) -> bool:
    """`?` is a wildcard in a resource name, but `...:secret:App?password:...` carries a value of its own. Only the text
    from the first `?` to the next `:` or `=` matters: a resource name has no `=`, and no `?` after its first `:`."""
    question = value.find("?")
    if question < 0:
        return False
    end = min((i for i in (value.find(":", question), value.find("=", question)) if i >= 0), default=-1)
    field = value[question:end].lower() if end >= 0 else ""
    if any(word in field for word in _FIELD_WORDS):
        return True
    # Later parts can be real ones (`...-??????:password:AWSCURRENT:`), so there the text after the word must look like a value.
    parts = re.split("[:=]", value[question:])
    return any(
        any(word in part.lower() for word in _FIELD_WORDS) and _looks_random(following) for part, following in zip(parts, parts[1:])
    )


# Only source-file endings: with any short ending, a value such as `VALUE.abcd:4821` would pass as a place in a file.
_FILE_POSITION_RE = re.compile(
    r"(?:[A-Za-z]:[\\/])?[\w./\\-]{1,256}\.(?:py|[cm]?[jt]sx?|java|kt|go|rs|rb|cs|php|swift|cpp|vue|sh|ps1):[0-9]{1,6}(?::[0-9]{1,6})?"
)


def _looks_random(token: str) -> bool:
    """8 or more characters with a letter and a digit, not a placeholder and not a place in a file (`login.test.ts:42`)."""
    # Cheap tests on the raw token first: a long crafted line asks this many thousands of times.
    if len(token) < 8 or not any(c.isdigit() for c in token) or not any(c.isalpha() for c in token):
        return False
    core = trim_outer_punctuation(token)
    return (
        len(core) >= 8
        and any(c.isdigit() for c in core)
        and any(c.isalpha() for c in core)
        and not _is_placeholder_trimmed(core)
        and not _FILE_POSITION_RE.fullmatch(core.lstrip("(").rstrip(".:)"))
    )


def _is_secret_resource_name(text: str, start: int, v_start: int, v_end: int) -> bool:
    """True when the value of the watched word at `start` is a cloud secret-manager name: the whole value is one, or the
    word is the `secret:` part of an AWS ARN, or a Google secret name is followed by `:latest`."""
    if v_end - v_start > 1024:
        return False
    value = trim_outer_punctuation(text[v_start:v_end])
    if _has_attached_field(value):
        return False
    if _RESOURCE_NAME_RE.fullmatch(value):
        return True
    before = text[max(0, start - _RESOURCE_REACH) : start]
    if text.startswith("secret:", start) and v_start == start + len("secret:"):
        return bool(_ARN_HEAD_AT_END_RE.search(before) and _ARN_NAME_RE.fullmatch(value))
    return value == "latest" and _GCP_HEAD_AT_END_RE.search(before) is not None


# A passphrase can be ordinary words. The words after the first are read as well: four or more plain words,
# all lower case or all capitalised, of which fewer than a quarter are function words. The assertion words are read the same way. A sentence does not pass: on every
# protected record, archive and guide of seven installs (11 candidate lines) this rule flags none.
# A gap of 9 or more is a break, not a separator: the long-text scan shortens every longer run of whitespace to 9
# characters (`ingest.SCAN_WS_RUN_CAP`), so 9 must never join two words.
_WORD_RUN_RE = re.compile(r"[A-Za-z]{1,32}(?:[ \t]{1,8}[A-Za-z]{1,32}){3,}")
# What may stand between a quoted assertion word and the next text: small gaps and punctuation. Then one character.
_AFTER_WORD_RE = re.compile(r"(?:[ \t]{1,8}(?![ \t])|[,;:.()\[\]{}/\\]){0,64}([^\s,;:.()\[\]{}/\\])")
_WORD_RUN_REACH = 512
_SAME_LINE_GAP_RE = re.compile(r"[^\S\r\n]*")
_TOKEN_RE = re.compile(r"\S+")
_FUNCTION_WORDS = frozenset(
    """a an the of from to is are was were be been being this that these those with without and or on in for at by as it its if
    no not but so than then there here what which who when where how why we you i they he she his her our your their my me us
    them do does did done has have had can could may might must shall should will would only also just still now yet any all
    each every some more most other same both one two into onto over under after before during between per via up down out off
    because while until never always already again very too such own see use uses used using means need needs set sets""".split()
)


def _is_word_passphrase(text: str, v_start: int, v_end: int) -> bool:
    if v_end - v_start > 32:
        return False
    first = trim_outer_punctuation(text[v_start:v_end]).lower()
    if not (first.isascii() and first.isalpha()) or (len(first) >= 6 and first not in _ASSERTION_WORDS):
        return False
    if _TYPE_ANNOTATION_RE.fullmatch(first) or any(word in first for word in _PLACEHOLDER_WORDS):
        return False
    opening = _OPENING_QUOTE_RE.match(text, v_start)
    begin = opening.end() if opening else v_start
    run = _WORD_RUN_RE.match(text, begin, begin + _WORD_RUN_REACH)
    if run is None:
        return False
    words = run.group(0).split()
    if not (all(w.islower() for w in words) or all(w.istitle() for w in words)):
        return False
    return 4 * sum(w.lower() in _FUNCTION_WORDS for w in words) < len(words)


def _is_quoted_phrase_after_assertion_word(text: str, v_start: int, v_end: int) -> bool:
    """True for `password: "expected Zq8..."`: the quoted value starts with an assertion word and goes on. The word alone in
    quotes, and a message that quotes something later (`expected 'ok' to be ...`), are not values."""
    opening = _OPENING_QUOTE_RE.match(text, v_start, v_end)
    if opening is None:
        return False
    if v_end - v_start > 32 or trim_outer_punctuation(text[v_start:v_end]).lower() not in _ASSERTION_WORDS:
        return False
    word_end = opening.end()
    while word_end < v_end and text[word_end].isalpha():
        word_end += 1
    after = _AFTER_WORD_RE.match(text, word_end)
    return after is not None and after.group(1) != opening.group(1)


def _is_value_after_assertion_word(text: str, v_start: int, v_end: int) -> bool:
    """True for `password: expected Zq8...`: a failing test prints the real value on the rest of the line. An ordinary
    message (`expected 'ok' to be 'UNAUTHENTICATED'`) has no token that looks random."""
    if v_end - v_start > 32 or trim_outer_punctuation(text[v_start:v_end]).lower() not in _ASSERTION_WORDS:
        return False
    if text[v_start].isalpha() and any(quote in text[v_start:v_end] for quote in _QUOTES):
        return False  # a quote that closes after the word was opened before the watched word: `password: expected`, ...
    # A gap counts as at most 9 characters, the length the long-text scan shortens it to, so both read equally far.
    left, pos = _WORD_RUN_REACH, v_end
    while True:
        gap = _SAME_LINE_GAP_RE.match(text, pos)
        left -= min(gap.end() - pos, 9)
        if left <= 0:
            return False
        token = _TOKEN_RE.match(text, gap.end(), gap.end() + left)
        if token is None:  # the line ends here
            return False
        if _looks_random(token.group()):
            return True
        left, pos = left - (token.end() - token.start()), token.end()


def keyword_value_is_secret(text: str, start: int, v_start: int, v_end: int, is_placeholder=_is_placeholder_value) -> bool:
    """The verdict for one `keyword: value` match: the watched word starts at `start`, its value is `text[v_start:v_end]`."""
    if _is_secret_resource_name(text, start, v_start, v_end):
        return False
    return (
        not is_placeholder(text[v_start:v_end])
        or _is_word_passphrase(text, v_start, v_end)
        or _is_quoted_phrase_after_assertion_word(text, v_start, v_end)
        or _is_value_after_assertion_word(text, v_start, v_end)
    )


RULES_COMPLETE = True  # last line on purpose: both users import it, so a file that was cut short is refused
