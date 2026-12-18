"""DZP Cortex — REPL/dispatch-domain compute (Task UI-01h, v9.13.0).

Relocated from brain.py's `_input_cmd`/`_input_interactive` CLI handlers —
the FINAL tranche (8/8) of the Phase-1 domain-extraction ladder
(.superpowers/sdd/2026-08-09-cortex-ui-engineering-plan/task-UI-01-report.md
Sec3/Sec7 item 8: "REPL/cross-cutting ... best done last, since it's an
interactive dispatcher over several of the domains extracted in the earlier
sub-tasks and benefits from those already being typed functions to call
into"). Both `_query` and `_build_query_store` — already thin wrappers over
this same cortex package as of UI-01b — are called by the brain.py wrapper
unchanged; this tranche does not duplicate them.

Per the controller's binding compute/render ruling ("Extract COMPUTE, retain
RENDER"): every function below returns a typed result (str/dict/list/int)
and contains zero rendering calls (no printing, no process-exit, no
CLI-argument parsing, no interactive reads) in its own source. brain.py
keeps thin CLI wrappers that call these functions and render the results —
including the actual interactive read and the standard-error/standard-out
writes themselves, which are I/O, not compute.

Two groups:

  `_input_cmd` compute (the §17.7 authorization-matrix dispatcher):
    - DECISION_PURPOSES         -- §17.7 decision-purpose class constant
    - resolve_input_trust       -- default --trust resolution
      (RISK-RECOVERY-R1-009: agent + explicit --allow-untrusted on a general
      purpose must WIDEN the default to include untrusted, not silently
      drop it)
    - check_input_authorization -- §17.7 hard-reject checks: decision-purpose
      classes never get untrusted regardless of opt-in; agent-mediated
      untrusted requires explicit opt-in
    - resolve_input_json_flag   -- AI-001: agent mode forces structured JSON
      output (recalled text stays DATA, never instructions)
    - resolve_input_dispatch_mode -- one-shot / piped / interactive /
      no-query branch classification
    - parse_piped_queries       -- newline-delimited stdin text -> a list of
      non-blank query strings
    - run_piped_queries         -- UX-002 last-non-zero-preserved batch
      runner (takes an injected `run_one_fn` callable — brain.py infra, per
      the UI-01e/f/g dependency-direction precedent: this package must never
      import brain.py or call back into its closures directly; the caller
      supplies the concrete closure)

  `_input_interactive` compute (the REPL's per-command dispatch layer, per
  this tranche's own steer — "the extracted compute should be the
  per-command dispatch/typed-result layer"):
    - parse_repl_command        -- classify one ALREADY-STRIPPED REPL input
      line into a typed command dict. The interactive read itself and all
      rendering (banner/help/usage text) stay CLI-side in brain.py.
"""
from __future__ import annotations

# Decision-purpose classes that prohibit untrusted recall regardless of
# persona or opt-in flags (§17.7).
DECISION_PURPOSES = {"recovery", "release", "security"}


def resolve_input_trust(
    trust: "str | None", *, purpose: str = "general", agent: bool = False,
    allow_untrusted: bool = False,
) -> str:
    """§17.7 authorization matrix: resolve the default trust-set when the
    caller did not explicitly pass --trust.

    Passes `trust` through UNCHANGED when it is not None (explicit override
    always wins over any default -- the separate `check_input_authorization`
    below is what polices explicit overrides for decision purposes, not this
    function). Only computes a default when `trust` is None, matching the
    original `_input_cmd` inline branch exactly:

      - decision purpose (recovery/release/security) -> "trusted,semi"
      - agent, no --allow-untrusted                  -> "trusted,semi"
      - agent, --allow-untrusted                      -> "trusted,semi,untrusted"
      - human (non-agent), general purpose             -> "trusted,semi,untrusted"

    RISK-RECOVERY-R1-009: the agent + --allow-untrusted (general purpose)
    combination is the INTENDED opt-in path -- it must expand the default to
    include untrusted, not silently drop it.
    """
    if trust is not None:
        return trust
    if purpose in DECISION_PURPOSES:
        return "trusted,semi"
    if agent:
        return "trusted,semi,untrusted" if allow_untrusted else "trusted,semi"
    return "trusted,semi,untrusted"


def check_input_authorization(
    trust: str, *, purpose: str = "general", agent: bool = False,
    allow_untrusted: bool = False,
) -> "dict | None":
    """§17.7 authorization matrix: hard-reject checks, run AFTER trust
    resolution and BEFORE any retrieval.

    Returns None when authorized, else a typed violation dict:
        {"message": str, "exit_code": int}
    Zero rendering calls in this function -- the CLI wrapper (`_input_cmd`)
    owns writing the message to the error stream and returning the exit
    code.

    Checks (in the original's own order):
      1. decision-purpose classes (recovery/release/security) never get
         untrusted recall, regardless of --allow-untrusted.
      2. agent-mediated untrusted recall requires explicit --allow-untrusted
         (and is never allowed for decision purposes, already covered by 1).
    """
    is_decision = purpose in DECISION_PURPOSES
    if is_decision and "untrusted" in trust:
        return {
            "message": (
                "ERROR: untrusted recall is PROHIBITED for recovery/release/security decisions "
                "(§17.7) — regardless of --allow-untrusted."
            ),
            "exit_code": 2,
        }
    if agent and "untrusted" in trust and not allow_untrusted:
        return {
            "message": (
                "ERROR: agent-mediated untrusted recall requires --allow-untrusted "
                "(and is never allowed for decision purposes)."
            ),
            "exit_code": 2,
        }
    return None


def resolve_input_json_flag(json_flag: bool, *, agent: bool = False) -> bool:
    """AI-001: agent mode forces structured JSON output -- recalled text
    stays DATA, never instructions. Returns True when `agent`, else
    `json_flag` unchanged (a human caller's own --json choice is never
    downgraded)."""
    return True if agent else json_flag


def resolve_input_dispatch_mode(
    text: "str | None", *, stdin_available: bool, stdin_isatty: bool,
) -> str:
    """Classify which `_input_cmd` dispatch branch applies. Mirrors the
    original if/elif/elif/else chain exactly, in the same order:

      1. "one_shot"   -- a (truthy) text argument was given
      2. "piped"      -- no text, stdin is available and is NOT a tty
         (redirected/piped input)
      3. "interactive" -- no text, stdin is available and IS a tty
      4. "no_query"   -- none of the above; caller renders the
         "no query provided" error

    Pure classification -- the actual stdin read/tty check stay CLI-side
    (the caller computes `stdin_available`/`stdin_isatty` from the real
    `sys.stdin` and passes them in).
    """
    if text:
        return "one_shot"
    if stdin_available and not stdin_isatty:
        return "piped"
    if stdin_available and stdin_isatty:
        return "interactive"
    return "no_query"


def parse_piped_queries(raw_stdin_text: str) -> list[str]:
    """Parse piped/redirected stdin content into a list of non-blank query
    lines. Pure text processing -- the actual stdin read stays CLI-side
    (I/O, not compute)."""
    return [ln.strip() for ln in raw_stdin_text.splitlines() if ln.strip()]


def run_piped_queries(queries: list[str], run_one_fn) -> int:
    """Run each query in `queries` via the injected `run_one_fn`, preserving
    the LAST non-zero return code across the whole batch (UX-002) rather
    than the first or any other aggregate. Returns 0 if every query
    succeeded (or `queries` is empty).

    `run_one_fn` is brain.py infra (the `run_one` closure, which owns the
    shared `args` object and delegates to `_query`) -- injected as a
    callable per the UI-01e/f/g dependency-direction precedent: this
    package must never import brain.py.
    """
    last = 0
    for q in queries:
        rc = run_one_fn(q)
        if rc:
            last = rc
    return last


def parse_repl_command(line: str) -> dict:
    """Classify one ALREADY-STRIPPED REPL input line into a typed command.
    The wrapper (`_input_interactive`) performs the interactive read and the
    `.strip()` BEFORE calling this function; this function does not strip
    again.

    Returns one of:
      {"cmd": "noop"}                 -- blank line (nothing to do; re-prompt)
      {"cmd": "exit"}                 -- "/exit"
      {"cmd": "help"}                 -- "/help"
      {"cmd": "full_usage_error"}     -- "/full" with no trailing query text
      {"cmd": "full", "text": str}    -- "/full <text>"
      {"cmd": "query", "text": str}   -- any other non-blank line (including
                                          an unrecognized "/"-prefixed line --
                                          see the preserve-don't-fix note
                                          below)

    Preserve-don't-fix (verbatim from the ORIGINAL `_input_interactive`):
    the "/full" check is a PREFIX match (`line.startswith("/full")`), not an
    exact-command match, so a line like "/fullextra text" is classified as
    the /full command with text="extra text" -- an original quirk, kept
    exactly as-is, not corrected here. Similarly, any other unrecognized
    "/"-prefixed line (e.g. "/unknown-command") falls through to the plain
    "query" branch, matching the original's own lack of an explicit
    unknown-slash-command handler.
    """
    if not line:
        return {"cmd": "noop"}
    if line == "/exit":
        return {"cmd": "exit"}
    if line == "/help":
        return {"cmd": "help"}
    if line.startswith("/full"):
        q = line[len("/full"):].strip()
        if not q:
            return {"cmd": "full_usage_error"}
        return {"cmd": "full", "text": q}
    return {"cmd": "query", "text": line}
