#!/usr/bin/env python3
"""
dzp.py — DZP Script Orchestration Entry Point
Domain Zero Protocol v9.13.0

Thin entry point that resolves the repo root from its own __file__ location
and delegates ALL logic to .protocol-state/script_coordinator.py.

The coordinator returns integer exit codes and prints all output internally.
dzp.py is a thin delegator: it parses args, calls the coordinator, and
propagates the exit code.  It never post-processes coordinator return values.

Usage:
    python dzp.py event <name> [--dry-run] [--json]
    python dzp.py status [--json]
    python dzp.py doctor [--json]
    python dzp.py cortex-ui [--host HOST] [--port PORT] [--no-browser]
                             [--readiness-timeout SECONDS] [--auto]
                             [--show-stepup]

Examples:
    python dzp.py event session-update --dry-run
    python dzp.py event pre-release
    python dzp.py event session-update --json
    python dzp.py status
    python dzp.py doctor
    python dzp.py cortex-ui
    python dzp.py cortex-ui --auto
    python dzp.py cortex-ui --show-stepup

Subcommands:
    event <name>   Run the event's registered steps.
    status         Show registered events/scripts and last run results.
    doctor         Run diagnostics on the orchestration system.
    cortex-ui      Launch the Cortex Browser UI (task UI-17, v9.13.0).
                   Foreground, Ctrl+C-driven by default; `--auto` spawns a
                   detached background instance for `/session start`'s
                   fail-soft autolaunch integration (see
                   cortex_ui/launcher.py and protocol/skills/session.md).
                   `--show-stepup` (SEC-CORTEXUI-9.13.0-007) retrieves, once,
                   the terminal step-up code / bootstrap URL an autolaunched
                   (non-interactive-stdout) instance withheld from its own
                   output rather than persisting it into a log file.

Flags:
    --dry-run      Show what would run without executing anything.
    --json         Print structured JSON output (forwarded to coordinator).

Exit codes:
    0   Success (or dry-run completed).
    1   One or more steps failed.  For fail-closed gate events (pre-release,
        pre-publish, pre-protected-edit) this means the gate is blocking the
        caller (SEC-ORCH-003). For `cortex-ui`, a non-loopback bind refusal
        or a readiness timeout.
    2   Usage / argument error.
    3   Registry or configuration error (RegistryError or unexpected error).

Developer notes:
    - dzp.py SHIPS in the public distro (USER ruling 2026-07-19, ISS-084/
      ISS-085): this file, .protocol-state/script_coordinator.py, and
      .protocol-state/script_dependencies.yaml (the "orchestration trio")
      are all included via scripts/distro/publish-manifest.yaml's
      include_files/include_state and are covered by the fail-closed
      manifest_completeness_offenders() Scope 5 gate in dzp_publish_core.py.
      This reverses an earlier "DEV-ONLY, must not ship" stance that this
      docstring used to state — that stance is stale and no longer true.
      scripts/distro/** itself (the release/publish TOOLING, as opposed to
      this orchestration trio) remains maintainer-only and is never shipped
      — see the pre-release/pre-publish note below.
    - The engine lives at .protocol-state/script_coordinator.py.
    - The registry lives at .protocol-state/script_dependencies.yaml.
    - Do NOT add output helpers that duplicate coordinator's own printing.
    - The coordinator does not expose a 'verbose' flag; do not forward one.
    - `pre-release` and `pre-publish` are MAINTAINER-ONLY events: their
      steps invoke scripts/distro/assert_version.py and
      scripts/distro/check_version_stamps.py, which are intentionally never
      shipped to a consumer install (scripts/distro/** stays out of the
      distro; see distro.gitignore + publish-manifest.yaml). Running either
      event on a consumer install fails closed with a clear
      "maintainer-only tooling not present in this install" diagnostic
      (script_coordinator.py::_missing_script_diagnostic, P2-b, v9.10.1) —
      this is expected, not a bug. See AI_INSTRUCTIONS.md's "Script
      Orchestration Events" section for the consumer-facing explanation.
    - `cortex-ui` (v9.13.0 UI-17) is NOT a coordinator event — it is a
      direct CLI feature delegating to `cortex_ui/launcher.py`, imported
      LAZILY (only inside the `cortex-ui` branch of `main()`) so that
      `status`/`doctor`/`event` keep working on an install that never
      installed the optional `requirements-cortex-ui.txt` ASGI stack
      (Starlette/Uvicorn/Pydantic) — a missing/broken cortex-ui subsystem
      is reported as a clear error on that one subcommand, never a crash
      on every other one.
    - `DZP_CORTEX_UI_REPO_ROOT` (optional env var, ISS-DAILYWSHEALTHGATE-
      9.13.0-001, v9.13.0): CLI/env-only override for the CONTENT repo root
      `cortex-ui` indexes/serves health for (never the orchestration
      engine's own `_REPO_ROOT`, never reachable from the browser/API —
      read once, here, before the ASGI app is ever constructed). Refuses
      loudly (exit 2) if set to a non-existent directory. CORRECTED
      BLAST-RADIUS NOTE (Megumi Tier-3 review, `.protocol-state/
      pending-appends/2026-09-18-megumi-DAILYWSHEALTHGATE-review.md`
      section 1, condition 3): this does NOT only change "which directory
      is treated as the content root." Absent `DZP_CORTEX_INSTALL_GROUP`
      (env) or a config `install_group`, it ALSO changes the resolved
      `cortex.paths.data_dir()` — the content index, `control.db` (owner
      identity/credential verifier), memories, model cache, and the
      launcher's own secret-delivery/step-up-code file all shift to a
      namespace keyed off the override path instead of the real repo.
      PAIRING IS ENFORCED, NOT MERELY ADVISED (Megumi Tier-3 re-review,
      `.protocol-state/pending-appends/2026-09-18-megumi-CORTEXUIREPOROOT-
      rereview.md` section 4, closing `ISS-LIVEDATADIRDELETE-9.13.0-001`'s
      pairing gap): an operator genuinely ran this exact override UNPAIRED
      once, while smoke-testing the disclosure-only precursor of this
      note, and it deleted this project's real, live Cortex data
      directory — a loud stderr line informs but does not gate, and
      informing was not enough. An override set WITHOUT a paired
      `DZP_CORTEX_INSTALL_GROUP` (env) or a non-empty `install_group` in
      `<override-root>/.protocol-state/brain/brain.config.yaml` is
      REFUSED (exit 2) before the launcher is ever invoked — it is never
      disclosed-and-allowed-to-proceed. "Non-empty" here means the value
      SANITIZES to non-empty via `cortex.paths._sanitize_group()` (the
      SAME function `resolve_install_segment()` itself consumes) — a
      value that is merely Python-truthy but whitespace-only or
      all-punctuation still sanitizes to "" and counts as unpaired
      (SEC-CORTEXUIPAIRINGSANITIZE-9.13.0-P2-001, Megumi Finding F2). A
      PAIRED, successful application
      still prints a loud, unconditional `OVERRIDE:` stderr line naming
      the variable, the resolved path, and which pairing mechanism was
      satisfied (never silent on success — SEC-CORTEXUIREPOROOT-9.13.0-
      P2-001, Megumi Tier-3 condition 2). These two levers must be set
      TOGETHER outside a test harness; there is no unpaired path anymore.
      PRECEDENCE MATCHES THE CONSUMER EXACTLY (SEC-CORTEXUIPAIRPRECEDENCE-
      9.13.0-P2-001, Megumi's re-review of F2 above): env
      `DZP_CORTEX_INSTALL_GROUP` wins outright whenever it is
      Python-truthy — config's `install_group` is consulted ONLY when env
      is unset or the empty string — exactly mirroring
      `resolve_install_segment()`'s own `env or config` precedence
      (`cortex/paths.py:99-105`), rather than sanitizing and testing each
      source independently (which previously let a Python-truthy-but-
      unsanitizable env value fall through to a separately-valid config
      label and be misclassified "paired" while the consumer had already
      committed to the unpaired formula). See
      `_resolve_cortex_ui_pairing()`'s own docstring.
      Intended for isolated test/dev use (e.g. tests/e2e/specs/cortex-ui/,
      which always pairs both env vars) so a fresh isolated install's
      health can settle against a small fixture repo instead of this
      project's own real content tree.
"""

from __future__ import annotations

import argparse
import os
import sys
import textwrap
from pathlib import Path

# Resolve repo root from this file's location (repo root = parent of dzp.py)
_REPO_ROOT = Path(__file__).parent.resolve()

# Add .protocol-state to path so we can import script_coordinator
_PROTOCOL_STATE = _REPO_ROOT / ".protocol-state"
if str(_PROTOCOL_STATE) not in sys.path:
    sys.path.insert(0, str(_PROTOCOL_STATE))

# AMD10-134 part 2 (ISS-AUTHRELAUNCHLOAD-9.13.0-001 / ISS-LOGINRECOVERYLOAD-9.13.0-001):
# `script_coordinator` (and the `project_state_manager` it pulls in) cost ~0.4 s to import
# and only the coordinator subcommands (`event`/`status`/`doctor`) use it. The short
# `cortex-ui --print-launcher-dir` / `--show-stepup` paths never do, and the relaunching
# e2e specs call them repeatedly under load, so the import is deferred until a
# coordinator subcommand actually runs. `dzp.ScriptCoordinator` / `dzp.RegistryError`
# stay readable (PEP 562 `__getattr__` below) and a test that assigns
# `dzp.ScriptCoordinator = ...` is still honoured: `_load_coordinator_symbols()` only
# fills in names that are not already module globals.


def _load_coordinator_symbols() -> None:
    """Import `ScriptCoordinator` / `RegistryError` into this module's globals (once)."""
    if "ScriptCoordinator" in globals() and "RegistryError" in globals():
        return
    from script_coordinator import RegistryError as _RegistryError
    from script_coordinator import ScriptCoordinator as _ScriptCoordinator

    globals().setdefault("ScriptCoordinator", _ScriptCoordinator)
    globals().setdefault("RegistryError", _RegistryError)


def __getattr__(name: str):
    if name in ("ScriptCoordinator", "RegistryError"):
        _load_coordinator_symbols()
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# v9.10.2 item-5 carried note: static fallback ONLY. This list existed as the
# hardcoded epilog text before this fix and had already drifted (missing
# post-migration/post-rotation/cortex-compact/cortex-rebuild-full, all added
# to script_dependencies.yaml across v9.6.0-v9.7.0/R3). It is used ONLY when
# the registry cannot be read at all (missing file, malformed YAML, PyYAML
# absent) so `--help` can never crash. The single source of truth for a
# working install is always the live registry via _registry_event_names().
# A14-1 (FEAT-CORTEXMANDATORY-9.13.0-001, 2026-09-06): "session-start" added
# in the SAME change that added the event to script_dependencies.yaml --
# _registry_event_names()'s live-registry/fallback parity is asserted by
# tests/test_dzp_entry_point.py; letting this list drift again is exactly
# the class of bug this fallback's own docstring warns about two lines down.
_STATIC_FALLBACK_EVENTS = [
    "session-start", "session-update", "session-end", "session-transfer", "ts-start", "ts-complete",
    "pre-protected-edit", "pre-release", "pre-publish", "toji-snapshot",
    "post-migration", "post-rotation", "cortex-compact", "cortex-rebuild-full",
]


def _registry_event_names(repo_root: Path) -> list[str]:
    """Best-effort: read event names directly from script_dependencies.yaml.

    Returns a sorted list of event names from the live registry. Falls back
    to `_STATIC_FALLBACK_EVENTS` on ANY failure (missing file, malformed
    YAML, missing PyYAML, empty/invalid events mapping) -- `--help` must
    always work, even on a broken install.
    """
    try:
        import yaml  # local import: keep --help working even if PyYAML is absent

        registry_path = repo_root / ".protocol-state" / "script_dependencies.yaml"
        with registry_path.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
        events = data.get("events") if isinstance(data, dict) else None
        if isinstance(events, dict) and events:
            return sorted(events.keys())
    except Exception:  # noqa: BLE001 - --help must never crash on a bad registry
        pass
    return list(_STATIC_FALLBACK_EVENTS)


def _load_protocol_config(repo_root: Path) -> dict | None:
    """Best-effort: read `protocol.config.yaml` into a plain dict. Returns
    `None` on ANY failure (missing file, malformed YAML, missing PyYAML, a
    parse result that isn't a dict) -- mirrors `_registry_event_names()`'s
    own fail-soft precedent immediately above (`--help`/every subcommand
    must always work, even on a broken or absent config file). `None` is
    exactly what `cortex_ui.launcher.main()`'s own `config: dict | None`
    parameter already treats as "use every built-in default" (see e.g.
    `plan_session_start_action()`'s `(config or {}).get(...)` idiom), so a
    load failure here degrades to the launcher's pre-existing behavior
    rather than a new failure mode.

    Task IMPL-CORTEXUIFIXEDORIGIN-9.13.0-001: added so the `cortex-ui`
    dispatch below can thread the real `protocol.config.yaml` (in
    particular `cortex_ui.port`, the fixed-origin default) into
    `cortex_ui.launcher.main()` -- prior to this task, EVERY invocation of
    `python dzp.py cortex-ui` (both the foreground path and the `--auto`
    path `/session start` actually runs) passed `config=None` here
    unconditionally, meaning `protocol.config.yaml`'s `cortex_ui.port` key
    was dead configuration: `session_start_autolaunch()`'s own `cfg.get(
    "port", 0)` line was live code, but always saw an empty `{}`, never the
    real file's value.
    """
    try:
        import yaml  # local import: keep every OTHER subcommand working even if PyYAML is absent

        config_path = repo_root / "protocol.config.yaml"
        with config_path.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001 - fail-soft, matches _registry_event_names()
        pass
    return None


def _resolve_cortex_ui_pairing_candidate(merged: dict, protocol_config: "dict | None") -> tuple[str, str]:
    """Return `(source, raw_value)`: the SINGLE winning (env|config) pairing input, chosen by the
    EXACT SAME precedence `cortex.paths.resolve_install_segment()` uses for its own `group =
    os.environ.get("DZP_CORTEX_INSTALL_GROUP") or str(config.get("install_group") or "")` line
    (`cortex/paths.py`, pinned here so future drift in either function is visible). Env wins
    OUTRIGHT whenever it is Python-truthy (`or` short-circuits on the RAW string, BEFORE any
    sanitization) -- the merged configuration's `install_group` is consulted ONLY when env is unset
    or the empty string. This function performs NO sanitization itself; it stays a pure mirror of
    the consumer's precedence, with none of its own opinion about validity. The caller
    (`_resolve_cortex_ui_pairing()`) sanitizes the returned `raw_value` exactly once via
    `cortex.paths._sanitize_group()`.

    `merged` is the ONE configuration the launcher itself will build and hand to
    `cortex.paths.resolve_install_segment()`: `cortex_ui.launcher._resolve_effective_config(candidate,
    protocol_config)`, i.e. the candidate's `brain.config.yaml` with the REAL repo's
    `protocol.config.yaml` `install_group` / `data_dir` laid over it
    (`SEC-CORTEXUIPAIRCONFIGLAYER-9.13.0-P2-001`, AMD10-144). This function no longer opens any
    YAML file itself: before that fix it read only the candidate's own file, so the pairing decision
    and the launcher could read different layers and disagree.

    Returns `("", "")` when neither env nor a usable config value is present. `source` is `"env"`,
    `"config"` (the candidate's `brain.config.yaml`) or `"protocol-config"` (the real repo's
    `protocol.config.yaml`, which wins over the candidate's file in the merge) -- meaningful ONLY once
    the caller's sanitize call finds `raw_value` non-empty; on its own it is never a pairing verdict
    (an env value of `"   "` still returns `("env", "   ")`, which the caller will then sanitize to
    `""` and correctly treat as unpaired).

    A non-string `install_group` (e.g. a YAML int/list/bool) is treated as ABSENT here, even though
    the consumer's own `str(x or "")` would coerce a Python-truthy non-string into a non-empty string
    and potentially accept it. This is a DELIBERATE divergence, not an oversight:
    SEC-CORTEXUIPAIRPRECEDENCE-9.13.0-P2-001's governing rule is that this predicate must never say
    PAIRED when the consumer resolves UNPAIRED, and the reverse -- refusing a combination the
    consumer would have accepted -- is the SAFE direction, never the unsafe one. See
    `tests/test_dzp_entry_point.py::test_non_string_config_install_group_with_env_unset_is_refused_exit_2`.

    No side effects and no I/O: reads `os.environ` and the two dicts it is given.
    """
    env_raw = os.environ.get("DZP_CORTEX_INSTALL_GROUP") or ""
    if env_raw:
        return "env", env_raw
    raw_group = merged.get("install_group") if isinstance(merged, dict) else None
    if isinstance(raw_group, str) and raw_group:
        # `_resolve_effective_config` lays the real repo's `install_group` over the candidate's whenever it
        # is truthy, so a truthy value there is the winner and the merged value IS that value.
        from_protocol_config = isinstance(protocol_config, dict) and bool(protocol_config.get("install_group"))
        return ("protocol-config" if from_protocol_config else "config"), raw_group
    return "", ""


def _resolve_cortex_ui_pairing(merged: dict, protocol_config: "dict | None") -> tuple[bool, str]:
    """SEC-CORTEXUIPAIRPRECEDENCE-9.13.0-P2-001 (Megumi Tier-3 re-review of F2, closing the residual gap
    in `ISS-LIVEDATADIRDELETE-9.13.0-001`'s pairing enforcement): returns `(is_paired, source)` for a
    `DZP_CORTEX_UI_REPO_ROOT` override -- i.e. whether `cortex.paths.resolve_install_segment()` (resolved
    later, inside `cortex_ui.launcher.main()`) will use an explicit install label rather than falling
    back to `install_id(candidate)` (a hash of the OVERRIDE path, keying an entirely different,
    possibly-live `data_dir()` -- see the blast-radius comment at this function's call site), and which
    source (`"env"`, `"config"` or `"protocol-config"`) supplied the winning value.

    Supersedes the prior `_cortex_ui_repo_root_override_is_paired()`, which sanitized env and config
    INDEPENDENTLY and OR'd the two booleans together -- a shape that let a Python-truthy-but-
    unsanitizable env value (e.g. `"   "` or `"@@@"`, the exact class
    SEC-CORTEXUIPAIRINGSANITIZE-9.13.0-P2-001/Finding F2 was written to catch) fall through to an
    independently-valid config label and be misclassified "paired", while the consumer's own
    `env or config` precedence had already committed to the unsanitizable env value and falls through
    to the UNPAIRED `install_id()` formula. This function instead delegates the winning-source
    selection to `_resolve_cortex_ui_pairing_candidate()` (a pure mirror of that SAME precedence) and
    sanitizes the ONE winning raw value exactly once -- there is no second, independent check of the
    other source once one has already won by precedence.

    `merged` / `protocol_config`: see `_resolve_cortex_ui_pairing_candidate()` -- the merged
    configuration is the launcher's own, computed ONCE by the caller and reused for the data-directory
    rule below, so no two readers can see different layers (`SEC-CORTEXUIPAIRCONFIGLAYER-9.13.0-P2-001`).

    Callers MUST use this single `(is_paired, source)` result for BOTH the refuse/allow decision and any
    `OVERRIDE:` disclosure wording -- never re-derive either independently from raw `os.environ`/config
    state a second time (that duplication is exactly what caused the disclosure line at the `main()`
    call site to print a false attribution before this fix).

    Fails CLOSED -- `(False, "")` -- if `cortex.paths._sanitize_group` cannot be imported (treated as
    "not paired", never degrading to plain truthiness) -- `_sanitize_group` is imported from
    `cortex.paths` (never duplicated here); it is reliably importable at this call site because
    `main()`'s `cortex-ui` branch always executes `from cortex_ui.launcher import main as
    _cortex_ui_main` before this function is ever called, which (via `cortex_ui/__init__.py`'s own
    `sys.path.insert(0, str(_BRAIN_DIR))`) puts `.protocol-state/brain` on `sys.path` first.
    """
    try:
        from cortex.paths import _sanitize_group
    except Exception:  # noqa: BLE001 - fail CLOSED: unimportable sanitizer => not paired
        return False, ""
    source, raw_value = _resolve_cortex_ui_pairing_candidate(merged, protocol_config)
    if _sanitize_group(raw_value):
        return True, source
    return False, ""


def _cortex_ui_data_dir_refusal(candidate: Path, merged: dict) -> "str | None":
    """SEC-CORTEXUIAMBIENTGROUP-9.13.0-P2-001 (AMD10-144, B7-c; USER ruling B7-2: NO break-glass override).

    Pairing proves the override resolves to SOME install label; it does not prove the install that label
    names was created for the override. An ambient `DZP_CORTEX_INSTALL_GROUP` set for a legitimate shared
    brain, plus `DZP_CORTEX_UI_REPO_ROOT` pointing at an unrelated scratch directory, passes the pairing
    check and then runs the UI against the live install's own data (owner credential, memories, telemetry).

    Returns a refusal message when the data directory the launcher would use ALREADY EXISTS and its install
    marker (`cortex.install_marker`, G1) is absent, unreadable, or records a repo root other than
    `candidate`; `None` (allow) when the directory does not exist yet (a first-time disposable install) or
    its marker records `candidate`. The marker's `repo_root_hash` is evidence about the DIRECTORY itself,
    which is why it is used rather than the install's liveness label (that label turns LIVE the moment an
    owner is enrolled, so a throwaway lane relaunched after enrollment would be refused) or a comparison
    with the real repo's segment (the live directory is the shared group's, which every checkout in the
    group resolves to).

    The directory is resolved WITHOUT creating anything (`cortex.paths.resolve_data_dir`, never
    `data_dir()`), from the SAME merged configuration the launcher will use. Any exception while
    resolving or reading fails TOWARD refusal."""
    resolved = None
    try:
        from cortex import install_marker as _install_marker
        from cortex import paths as _cortex_paths

        resolved = _cortex_paths.resolve_data_dir(candidate, merged)
        if not resolved.exists():
            return None
        if _install_marker.marker_matches_repo(resolved, candidate):
            return None
        why = "its install marker is missing, unreadable, or records a different repo"
    except Exception as exc:  # noqa: BLE001 - fail CLOSED: an unverifiable directory is refused
        why = f"it could not be checked ({type(exc).__name__})"
    where = f"the Cortex data directory\n{resolved}\n" if resolved is not None else "the Cortex data directory "
    return (
        f"[cortex-ui] REFUSED: DZP_CORTEX_UI_REPO_ROOT={candidate} would run the Cortex UI against "
        f"{where}"
        f"which was not created for that content root ({why}).\n"
        f"An ambient DZP_CORTEX_INSTALL_GROUP, a data_dir setting or DZP_CORTEX_DATA_DIR that points at a\n"
        f"real install makes an override look paired while still resolving to that install's own data\n"
        f"(its owner credential, memories and telemetry). Use a fresh install group and a fresh data\n"
        f"directory for a scratch content root, or unset DZP_CORTEX_UI_REPO_ROOT. There is no override for\n"
        f"this refusal. Nothing was launched or changed (SEC-CORTEXUIAMBIENTGROUP-9.13.0-P2-001)."
    )


def _build_epilog(repo_root: Path) -> str:
    """Build the parser epilog's event list dynamically from the live
    registry (with the static fallback above), so it can no longer silently
    drift out of sync with script_dependencies.yaml the way the old hardcoded
    text did.
    """
    events_line = "Events: " + ", ".join(_registry_event_names(repo_root))
    # break_on_hyphens=False: event names are hyphenated (e.g. post-rotation,
    # pre-protected-edit) -- textwrap's default hyphen-breaking would split
    # them mid-word across lines.
    wrapped = textwrap.wrap(
        events_line, width=68, subsequent_indent="        ", break_on_hyphens=False
    )
    events_block = "\n".join(wrapped)
    return (
        f"{events_block}\n"
        "\n"
        "Gate events (pre-release, pre-protected-edit, pre-publish) are\n"
        "fail-closed: any failure exits non-zero (blocks CI / caller).\n"
        "\n"
        "pre-release and pre-publish are MAINTAINER-ONLY (maintainer-only;\n"
        "requires unshipped scripts/distro tooling) — their steps invoke\n"
        "scripts/distro/assert_version.py and check_version_stamps.py,\n"
        "which are intentionally never shipped to a consumer install. See\n"
        "AI_INSTRUCTIONS.md's Script Orchestration Events section."
    )


def _installed_protocol_version(repo_root: Path) -> str:
    """BUG-DOCTORCONSUMERNOISE-9.13.0-001: the help banner hard-coded a release
    number and went stale (it still said v9.10.0 three minors later). Read the
    installed version from protocol.config.yaml's `versioning.protocol_version`
    instead, fail-soft: an unreadable config yields a banner with no version
    rather than a crash or a wrong number."""
    config = _load_protocol_config(repo_root) or {}
    versioning = config.get("versioning")
    version = versioning.get("protocol_version") if isinstance(versioning, dict) else None
    return f"v{version}" if version else "(version unknown)"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dzp",
        description=f"DZP Script Orchestration — Domain Zero Protocol {_installed_protocol_version(_REPO_ROOT)}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_build_epilog(_REPO_ROOT),
    )
    sub = parser.add_subparsers(dest="subcommand")

    # event subcommand
    ev = sub.add_parser("event", help="Run a lifecycle event's steps")
    ev.add_argument("name", help="Event name (e.g. session-update, pre-release)")
    ev.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would run; execute nothing",
    )
    ev.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON output",
    )

    # status subcommand
    status = sub.add_parser("status", help="Show registered events and last run results")
    status.add_argument("--json", action="store_true", help="Print structured JSON output")

    # doctor subcommand
    doctor = sub.add_parser("doctor", help="Run diagnostics on the orchestration system")
    doctor.add_argument("--json", action="store_true", help="Print structured JSON output")

    # cortex-ui subcommand (v9.13.0 UI-17) — registered here ONLY so it
    # appears in `--help` output; its own argv is intercepted and handed to
    # cortex_ui.launcher's own parser BEFORE this parser ever runs (see
    # main()). `nargs=argparse.REMAINDER` was tried first and rejected: it
    # has a documented argparse quirk (bpo-17050) where a REMAINDER
    # positional immediately following a subparsers action fails to
    # capture a leading `-`-prefixed token (e.g. `--help`) at all, raising
    # "unrecognized arguments" from the PARENT parser instead of ever
    # reaching the subparser -- reproduced directly against this exact
    # subparsers()+REMAINDER shape before this comment was written.
    sub.add_parser(
        "cortex-ui",
        help="Launch the Cortex Browser UI (loopback-only, task UI-17); "
        "run 'python dzp.py cortex-ui --help' for its own options",
        add_help=False,
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    """
    Entry-point returning an exit code.

    Exit codes:
        0  — success
        1  — step(s) failed; for fail-closed gates this is a blocking failure
             (SEC-ORCH-003)
        2  — usage error
        3  — registry / configuration error
    """
    raw_argv = list(sys.argv[1:]) if argv is None else list(argv)

    # cortex-ui (v9.13.0 UI-17): intercepted BEFORE the top-level parser
    # ever runs, and handed to cortex_ui.launcher's own argument parser
    # verbatim -- see _build_parser()'s cortex-ui registration comment for
    # why (argparse REMAINDER + subparsers does not reliably capture a
    # leading `-`-prefixed token such as `--help`).
    if raw_argv[:1] == ["cortex-ui"]:
        try:
            from cortex_ui.launcher import main as _cortex_ui_main
        except Exception as exc:  # noqa: BLE001
            print(
                f"\n[ERROR] cortex-ui subsystem is unavailable on this install "
                f"({exc}). Install requirements-cortex-ui.txt to enable it.",
                file=sys.stderr,
            )
            return 3
        # Task IMPL-CORTEXUIFIXEDORIGIN-9.13.0-001: load the real
        # protocol.config.yaml (fail-soft -- see _load_protocol_config()'s
        # own docstring) so cortex_ui.launcher.main() can resolve its
        # fixed-origin default port from `cortex_ui.port` instead of always
        # seeing `config=None`.
        #
        # A8.1 (SEC-CORTEXUICONFIGCONFLATION-9.13.0-001 closure): the dict
        # this line hands to `_cortex_ui_main()` is the RAW protocol.config.
        # yaml mapping -- it is never passed to any Cortex-facing code
        # (create_app()/the 13 default_*_resource_factory() call sites)
        # directly. `cortex_ui.launcher.main()`'s own FIRST statement merges
        # it with the REAL Cortex configuration
        # (`cortex.config.load(repo_root)`, the only reader of
        # `.protocol-state/brain/brain.config.yaml`) via
        # `_resolve_effective_config()`, overlaying ONLY this dict's
        # `cortex_ui` namespace -- see that function's own docstring for why
        # the merge happens there (a single call site, before ANY downstream
        # consumer) rather than here.
        #
        # ISS-DAILYWSHEALTHGATE-9.13.0-001 (2026-09-17): `DZP_CORTEX_UI_
        # REPO_ROOT`, an OPTIONAL, CLI/env-only content-repo-root override,
        # read exactly ONCE, here, at process-launch time -- never inside
        # any ASGI route, so never reachable from the browser or any HTTP
        # request. Affects the `repo_root` handed to `cortex_ui.
        # launcher.main()` (via the ALREADY-EXISTING `repo_root=` parameter
        # that function has always accepted); `_REPO_ROOT` itself (used
        # above for sys.path/script_coordinator imports) and the
        # `protocol.config.yaml` this branch loads via
        # `_load_protocol_config(_REPO_ROOT)` (providing `cortex_ui.port`/
        # etc.) are BOTH left resolving the real repo unconditionally,
        # exactly as before.
        #
        # CORRECTED BLAST-RADIUS (SEC-CORTEXUIREPOROOT-9.13.0-P2-001,
        # Megumi Tier-3 condition 3, `.protocol-state/pending-appends/
        # 2026-09-18-megumi-DAILYWSHEALTHGATE-review.md` section 1): this
        # is NOT scoped to "content indexing/health/config" alone. Absent
        # `DZP_CORTEX_INSTALL_GROUP` (env) or a config `install_group`,
        # `cortex.paths.resolve_install_segment()` falls back to
        # `install_id(repo_root)` -- so this override ALSO changes the
        # resolved `cortex.paths.data_dir()`: the content index,
        # `control.db` (owner identity/Argon2id credential verifier, SIEM
        # telemetry root), memories, model cache, and the launcher's own
        # secret-delivery/step-up-code/running-state files all shift to a
        # namespace keyed off the OVERRIDE path, not the real repo.
        #
        # PAIRING IS NOW ENFORCED, NOT MERELY ADVISED (Megumi Tier-3
        # re-review, `.protocol-state/pending-appends/2026-09-18-megumi-
        # CORTEXUIREPOROOT-rereview.md` section 4, closing
        # `ISS-LIVEDATADIRDELETE-9.13.0-001`'s pairing gap): an operator
        # (human or agent) genuinely ran this exact override UNPAIRED once,
        # while smoke-testing this very feature, and it deleted this
        # project's real, live Cortex data directory -- a loud stderr line
        # informs but does not gate, and informing was not enough. An
        # UNPAIRED override (neither `DZP_CORTEX_INSTALL_GROUP` set nor a
        # non-empty `install_group` in `<override-root>/.protocol-state/
        # brain/brain.config.yaml`, see `_cortex_ui_repo_root_override_is_
        # paired()` above) is now REFUSED (exit 2) below, before
        # `_cortex_ui_main()` is ever called -- never merely disclosed and
        # allowed to proceed. The only real caller today (`tests/e2e/
        # specs/cortex-ui/`) always pairs both in the SAME `extraEnv`
        # object -- see that spec's own `resolveDataDir()`/`beforeAll` for
        # the established pattern -- so this refusal is invisible to every
        # real user of this feature.
        #
        # Same threat model as the pre-existing `DZP_CORTEX_INSTALL_GROUP`
        # lever (`cortex/paths.py`, `BUG-CORTEX-001`): an actor able to set
        # env vars for a process they are themselves spawning already
        # controls what that process does -- this is not a new privilege
        # boundary. Refuses LOUDLY (never a silent fallback to the real
        # repo) when set to a path that does not resolve to an existing
        # directory, and now ALSO refuses LOUDLY when unpaired, and prints
        # a loud, unconditional `OVERRIDE:` stderr line on every PAIRED,
        # successful application (never silent on success either --
        # condition 2 of the original review; no flag suppresses any of
        # this). The existing `paths.py::validate_data_dir()` OS-temp-dir
        # safety check still runs, unconditionally, on whatever `repo_root`
        # is in play -- `--allow-unsafe-data-dir` is not read, implied, or
        # affected by this variable in any way. See the implementation
        # record for the full security reasoning: `.protocol-state/
        # pending-appends/2026-09-17-yuuji-DAILYWSHEALTHGATE-
        # implementation.md` (original) and its section 12/13 (incident +
        # pairing-enforcement remediation).
        cortex_content_repo_root: Path = _REPO_ROOT
        # AMD10-144 (B7-c, SEC-CORTEXUIPAIRCONFIGLAYER-9.13.0-P2-001): loaded ONCE and used for the pairing
        # check, the data-directory rule AND the launcher call below, so the three can never read
        # different copies of the real repo's protocol.config.yaml.
        _protocol_config = _load_protocol_config(_REPO_ROOT)
        repo_override = os.environ.get("DZP_CORTEX_UI_REPO_ROOT")
        if repo_override:
            candidate = Path(repo_override).resolve()
            if not candidate.is_dir():
                print(
                    f"[cortex-ui] REFUSED: DZP_CORTEX_UI_REPO_ROOT={repo_override!r} does not "
                    f"resolve to an existing directory ({candidate}).",
                    file=sys.stderr,
                )
                return 2
            # SEC-CORTEXUIPAIRPRECEDENCE-9.13.0-P2-001: computed ONCE here;
            # both the refuse/allow decision immediately below AND the
            # OVERRIDE: wording selector further down reuse this SAME
            # (is_paired, pairing_source) tuple -- neither re-derives from
            # raw os.environ/config state independently (see
            # _resolve_cortex_ui_pairing()'s own docstring for why that
            # duplication was the root cause of the finding this closes).
            # AMD10-144 (B7-c): the SAME merged configuration, built by the SAME function and with the SAME
            # arguments `cortex_ui.launcher.main()` uses, so the pairing decision and the launcher cannot
            # read different layers (SEC-CORTEXUIPAIRCONFIGLAYER-9.13.0-P2-001). A configuration the
            # launcher would refuse to load is refused here, in the same "[cortex-ui] REFUSED:" shape.
            try:
                from cortex_ui.launcher import _resolve_effective_config

                _merged_config = _resolve_effective_config(candidate, _protocol_config)
            except Exception as exc:  # noqa: BLE001 - CortexConfigError, or anything else: fail CLOSED
                print(
                    f"[cortex-ui] REFUSED: DZP_CORTEX_UI_REPO_ROOT={candidate}: the Cortex configuration "
                    f"cannot be loaded ({exc if type(exc).__name__ == 'CortexConfigError' else type(exc).__name__}).",
                    file=sys.stderr,
                )
                return 2
            _is_paired, _pairing_source = _resolve_cortex_ui_pairing(_merged_config, _protocol_config)
            if not _is_paired:
                print(
                    f"[cortex-ui] REFUSED: DZP_CORTEX_UI_REPO_ROOT={candidate} is set without a paired\n"
                    f"DZP_CORTEX_INSTALL_GROUP (env) or install_group ({candidate}/.protocol-state/brain/\n"
                    f"brain.config.yaml) -- set one of these to a value that SANITIZES to something\n"
                    f"non-empty (whitespace-only and all-punctuation values do not count as paired, even\n"
                    f"though they are set) before overriding the content repo root, or omit\n"
                    f"DZP_CORTEX_UI_REPO_ROOT entirely. Unpaired use previously caused a live-data-directory\n"
                    f"loss (ISS-LIVEDATADIRDELETE-9.13.0-001); see SEC-CORTEXUIREPOROOT-9.13.0-P2-001,\n"
                    f"SEC-CORTEXUIPAIRINGSANITIZE-9.13.0-P2-001, SEC-CORTEXUIPAIRPRECEDENCE-9.13.0-P2-001.\n"
                    f"The launcher also lays install_group from {_REPO_ROOT}/protocol.config.yaml over the\n"
                    f"file above, and that value wins (SEC-CORTEXUIPAIRCONFIGLAYER-9.13.0-P2-001).",
                    file=sys.stderr,
                )
                return 2
            # SEC-CORTEXUIAMBIENTGROUP-9.13.0-P2-001: refuse a data directory that already exists but was not
            # created for this content root (no break-glass override, USER ruling B7-2).
            _data_dir_refusal = _cortex_ui_data_dir_refusal(candidate, _merged_config)
            if _data_dir_refusal is not None:
                print(_data_dir_refusal, file=sys.stderr)
                return 2
            # SEC-CORTEXUIPAIRCONFIGLAYER-9.13.0-P2-001 (USER ruling B7-3: loud disclosure only; the marker rule
            # above is the protection): when the REAL repo's protocol.config.yaml chooses the data
            # directory, say so, whatever the override target's own configuration says. Printed only AFTER
            # the marker refusal check has passed, so a refused launch carries no OVERRIDE: line
            # (SEC-CORTEXUIOVERRIDERESID-9.13.0-P3-001, Megumi AMD10-144 Finding 2).
            if isinstance(_protocol_config, dict) and _protocol_config.get("data_dir"):
                print(
                    f"OVERRIDE: [cortex-ui] DZP_CORTEX_UI_REPO_ROOT={candidate} is in effect and "
                    f"{_REPO_ROOT}/protocol.config.yaml sets data_dir={_protocol_config.get('data_dir')} -- the "
                    f"REAL repo's protocol.config.yaml, not the override target, chose the Cortex data directory "
                    f"(SEC-CORTEXUIPAIRCONFIGLAYER-9.13.0-P2-001).",
                    file=sys.stderr,
                )
            cortex_content_repo_root = candidate
            # SEC-CORTEXUIREPOROOT-9.13.0-P2-001 (Megumi Tier-3 condition 2):
            # loud, unconditional, unsuppressible on every SUCCESSFUL
            # (== PAIRED, per the refusal above) application -- house
            # `OVERRIDE:` stderr-line convention (CLAUDE.md's `DZP_ALLOW_*`
            # override registry; `.protocol-state/script_coordinator.py`'s
            # own `OVERRIDE: ` lines). Printed exactly once, here, before
            # `_cortex_ui_main()` is ever called -- never inside any ASGI
            # route. States the variable name, the RESOLVED absolute path,
            # and WHICH pairing mechanism satisfied the refusal check above
            # -- never a claim that could be false (e.g. never says
            # "DZP_CORTEX_INSTALL_GROUP is set" when pairing was actually
            # satisfied by the override target's own `install_group` config
            # key instead). The `DZP_CORTEX_INSTALL_GROUP`-set branch's
            # wording is UNCHANGED from the original condition-2 fix
            # (Megumi Tier-3 re-review section 4 kept it verbatim). The
            # "unpaired" branch this print used to have (disclose-and-
            # proceed) is now UNREACHABLE and has been replaced by the
            # refusal above -- an unpaired override can no longer reach
            # this line at all.
            #
            # SEC-CORTEXUIPAIRPRECEDENCE-9.13.0-P2-001: this selector used
            # to re-derive "why" pairing succeeded via a SECOND, independent
            # `os.environ.get("DZP_CORTEX_INSTALL_GROUP")` truthiness check
            # -- which could disagree with the refusal check above in
            # exactly the scenario this id fixes (env Python-truthy but
            # unsanitizable, config separately valid: the old refusal check
            # would say "paired via config" while this selector, re-testing
            # raw env truthiness, would print the ENV wording -- a false
            # attribution). It now reuses the SAME `_pairing_source` the
            # refusal check above already computed, so the two can never
            # disagree.
            if _pairing_source == "protocol-config":
                print(
                    f"OVERRIDE: [cortex-ui] DZP_CORTEX_UI_REPO_ROOT={candidate} applied "
                    f"(install_group is set in {_REPO_ROOT}/protocol.config.yaml -- the data "
                    f"directory/install identity follows that install group, not this override).",
                    file=sys.stderr,
                )
            elif _pairing_source == "env":
                print(
                    f"OVERRIDE: [cortex-ui] DZP_CORTEX_UI_REPO_ROOT={candidate} applied "
                    f"(DZP_CORTEX_INSTALL_GROUP is set -- the data directory/install "
                    f"identity follows the install group, not this override).",
                    file=sys.stderr,
                )
            else:
                print(
                    f"OVERRIDE: [cortex-ui] DZP_CORTEX_UI_REPO_ROOT={candidate} applied "
                    f"(install_group is set in {candidate}/.protocol-state/brain/"
                    f"brain.config.yaml -- the data directory/install identity "
                    f"follows that install group, not this override).",
                    file=sys.stderr,
                )
        return _cortex_ui_main(
            raw_argv[1:], repo_root=cortex_content_repo_root, config=_protocol_config
        )

    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.subcommand is None:
        parser.print_help()
        return 2

    _load_coordinator_symbols()
    coord = ScriptCoordinator(repo_root=_REPO_ROOT)

    if args.subcommand == "event":
        try:
            # coordinator.run_event returns int (0=success, 1=failure).
            # Fail-closed gate events return 1 when a required step fails,
            # preserving SEC-ORCH-003 without any FailClosedError exception.
            return coord.run_event(
                args.name,
                dry_run=args.dry_run,
                json_output=args.json,
            )
        except RegistryError as exc:
            print(f"\n[ERROR] Registry error: {exc}", file=sys.stderr)
            return 3
        except Exception as exc:  # noqa: BLE001
            print(f"\n[ERROR] Unexpected error during event '{args.name}': {exc}", file=sys.stderr)
            return 3

    if args.subcommand == "status":
        try:
            return coord.status(json_output=args.json)
        except Exception as exc:  # noqa: BLE001
            print(f"\n[ERROR] Status failed: {exc}", file=sys.stderr)
            return 3

    if args.subcommand == "doctor":
        try:
            return coord.doctor(json_output=args.json)
        except Exception as exc:  # noqa: BLE001
            print(f"\n[ERROR] Doctor failed: {exc}", file=sys.stderr)
            return 3

    # NOTE: "cortex-ui" is never reached here -- it is intercepted at the
    # very top of this function, before `parser.parse_args()` runs (see
    # above). The subparser registered in `_build_parser()` exists solely
    # so `python dzp.py --help` lists it; `args.subcommand == "cortex-ui"`
    # is therefore unreachable dead code and deliberately not duplicated.

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
