"""Facade: Themes domain (governing Sec10 row: validate, install locally,
inspect manifest, preview, activate, deactivate, remove, and revert to
Professional Mode).

v9.13.0 dzp-train `train_20260817T210601Z_cortex-ui-full-ship`, P3 wave
P3-I dispatch group I-B (rows T3.27a-T3.27d): the theme package persistence/
ingestion/render/atomic-activation pipeline replacing the earlier stub-only
wiring. Governing design docs, all read in full before this rewrite:
`docs/superpowers/specs/2026-08-19-p3t-theme-package-persistence.md` (Todo),
`.protocol-state/pending-appends/2026-08-19-megumi-p3t-theme-threat-
model.md` (Megumi), `docs/superpowers/specs/2026-08-19-p3t-theme-gallery-
ux.md` (Nobara).

TWO CONNECTIONS, NOT ONE (T3.27a's storage split): every function that
touches theme identity/content now needs BOTH a `control.db` connection
(`conn`, identity/provenance/activation state -- unchanged from before this
rewrite) AND a `brain.db` connection (`brain_conn`, the renderable content
-- NEW this task, per `cortex/control/themes.py`'s own hard-fail ordering
requirement: content must be durably written to brain.db BEFORE any
control.db row is written). This is a REQUIRED, disclosed widening of every
request dataclass that touches install/preview/inspect/activate.

ATOMIC ACTIVATION (`T3.27d` / `DESIGN-002`): `activate_theme()`/
`deactivate_theme()`/`revert_to_professional()` below are now the SINGLE
transaction owner for the "theme activation-state row + `effective_
preferences.active_theme`" invariant -- each opens ONE `BEGIN IMMEDIATE` on
`conn`, calls `cortex.control.themes.deactivate_all()`/`set_activation_
state()` (which no longer commit internally, see that module's own
docstring) and `cortex.control.profile.update_preference(...,
_own_transaction=False)` (see that function's own docstring for the
disclosed, narrow, backward-compatible addition that makes this possible),
then issues ONE `COMMIT`. Any exception anywhere in that sequence -- an
unknown theme id, a stale `expected_revision`, or any other mid-operation
failure -- rolls back the WHOLE sequence, so the previously-active theme
(if any) is guaranteed to still be active after a failed activation
attempt. This is the "single transaction owner... remove the nested
commit() calls" fix the plan row names concretely.

RENDER/PREVIEW INTEGRITY (`T3.27c`, Toji's requirement): `preview_theme()`
and `activate_theme()` both resolve renderable content through the SAME
function, `cortex.theme_content.resolve_package_content()` -- there is no
separate "preview renderer." `inspect_manifest()`/`preview_theme()` now
return the RESOLVED, TYPED package content (not merely the stored
`validation_result` summary blob), plus CSP-safe, server-generated custom-
property strings (`cortex.theme_content.resolve_css_custom_properties()`)
ready for the frontend to apply -- see that function's own docstring for
why this is the render-time containment boundary named by `AMD1-P1-2b`.

CAPABILITY CLASSES (unchanged from the original stub declarations --
governing Sec6.3, the FUNCTION is the unit of classification): validation/
inspection/preview/gallery-listing/accent-read are `read`; install/
activate/deactivate/revert/accent-set are `mutate`; removal deletes
installed content (irreversible without a fresh re-install) -- `destructive`.

SCOPE (T3.27, disclosed narrowing, see `cortex.control.themes`'s own module
docstring for the full ingestion-channel disclosure): v9.13.0 ships Level-1
VISUAL themes only, ingested as a JSON manifest descriptor (no binary asset
upload transport exists in this codebase yet). Level-2 persona packs are
rejected at validation time, not silently accepted.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from cortex.control import profile as _profile_mod
from cortex.control import themes as _themes_mod
from cortex import theme_content as _theme_content_mod

from . import capability

# Matches profile.py's own SCOPE_OWNER_GLOBAL usage -- accent_hue and
# active_theme are both owner-global preferences (governing §7.2), never a
# project-override or preview write from this module.
_OWNER_SCOPE = _profile_mod.SCOPE_OWNER_GLOBAL
_PROFESSIONAL_THEME_ID = "domain-zero-professional"


# ===========================================================================
# Accent hue (T3.22-T3.23) -- read/set-accent subset, per plan row
# (UNCHANGED by this task -- no theme-content concern here at all)
# ===========================================================================


@dataclass(frozen=True)
class AccentHueRequest:
    conn: Any  # sqlite3.Connection, already opened against control.db
    repo_root: Any  # str | Path
    config: "dict | None" = None


@dataclass(frozen=True)
class AccentHueResult:
    hue: float
    revision: int


@capability("read")
def get_accent_hue(request: AccentHueRequest) -> AccentHueResult:
    resolved = _profile_mod.resolve_effective_profile(request.conn, request.repo_root, request.config)
    return AccentHueResult(hue=float(resolved.values["accent_hue"]), revision=resolved.revision)


@dataclass(frozen=True)
class SetAccentHueRequest:
    conn: Any  # sqlite3.Connection, already opened against control.db
    repo_root: Any  # str | Path
    hue: float
    expected_revision: int
    actor: str = "owner"
    config: "dict | None" = None


@capability("mutate")
def set_accent_hue(request: SetAccentHueRequest) -> AccentHueResult:
    resolved = _profile_mod.update_preference(
        request.conn,
        request.repo_root,
        request.config,
        scope=_OWNER_SCOPE,
        key="accent_hue",
        value=request.hue,
        actor=request.actor,
        expected_revision=request.expected_revision,
    )
    return AccentHueResult(hue=float(resolved.values["accent_hue"]), revision=resolved.revision)


# ===========================================================================
# Gallery listing (T3.27 addition)
# ===========================================================================


@dataclass(frozen=True)
class ThemeGalleryRequest:
    conn: Any  # sqlite3.Connection, already opened against control.db


@dataclass(frozen=True)
class ThemeGalleryResult:
    themes: "tuple[dict, ...]" = field(default_factory=tuple)


@capability("read")
def list_installed_themes(request: ThemeGalleryRequest) -> ThemeGalleryResult:
    rows = _themes_mod.list_themes(request.conn)
    return ThemeGalleryResult(themes=tuple(rows))


# ===========================================================================
# Validate / inspect / preview (all `read`)
# ===========================================================================


@dataclass(frozen=True)
class ThemePackageRequest:
    """`manifest` is the JSON descriptor itself; `source` is a free-text
    provenance label, stored verbatim in `theme_installations.source` on
    install. `conn` (control.db) is required for `install_theme` only.
    `brain_conn` (T3.27a, NEW this task) is REQUIRED for `install_theme`
    -- the already-open `brain.db` connection this module's caller (the
    route layer) must supply so `cortex.control.themes.install_theme()`
    can satisfy its own hard-fail write-order requirement (content in
    brain.db BEFORE any control.db row exists)."""

    manifest: "Mapping[str, object]"
    source: str = "local"
    conn: Any = None  # sqlite3.Connection, required for install_theme only
    brain_conn: Any = None  # sqlite3.Connection (brain.db), required for install_theme only


@dataclass(frozen=True)
class ThemeReportResult:
    report: dict


@capability("read")
def validate_theme(request: ThemePackageRequest) -> ThemeReportResult:
    report = _themes_mod.validate_manifest(request.manifest)
    return ThemeReportResult(report=report.as_dict())


@dataclass(frozen=True)
class ThemeIdRequest:
    theme_id: str
    conn: Any = None  # sqlite3.Connection, already opened against control.db
    brain_conn: Any = None  # sqlite3.Connection (brain.db) -- required for preview/inspect/activate render resolution
    repo_root: Any = None  # str | Path -- required for activate/deactivate (preference write)
    config: "dict | None" = None
    actor: str = "owner"


def _row_with_parsed_report(row: dict) -> dict:
    """Merges a `theme_installations` row with its stored `validation_result`
    JSON blob parsed back into a nested object -- callers get one coherent
    dict rather than a doubly-JSON-encoded string field."""
    import json as _json

    merged = dict(row)
    raw = merged.get("validation_result")
    if isinstance(raw, str):
        try:
            merged["validation_result"] = _json.loads(raw)
        except ValueError:
            pass  # leave the raw string -- never crash a read on a malformed stored blob
    return merged


def _attach_render_content(report: dict, brain_conn: Any) -> dict:
    """T3.27c: attaches the RESOLVED, renderable content -- typed tokens,
    asset names, and CSP-safe custom-property strings -- to a theme report,
    reading through `cortex.theme_content.resolve_package_content()` (the
    ONE content-resolution function both preview and activation use, per
    Toji's requirement). If `content_state` is not `'ready'` (i.e.
    `'unavailable'` -- a pre-T3.27a row with no persisted content, or
    `brain_conn` was not supplied), `render` is set to `None` rather than
    raising -- this is Nobara's honest `installed-unrenderable` state
    (gallery UX design §5.1), never a hard error for a legitimately
    unrenderable theme."""
    report = dict(report)
    package_content_hash = report.get("package_content_hash")
    content_state = report.get("content_state")
    if content_state != "ready" or not package_content_hash or brain_conn is None:
        report["render"] = None
        return report
    try:
        resolved = _theme_content_mod.resolve_package_content(brain_conn, package_content_hash)
    except Exception:  # noqa: BLE001 - a resolution failure degrades to "unrenderable", never a crash
        report["render"] = None
        return report
    report["render"] = {
        "tokens": resolved["tokens"],
        "assets": resolved["assets"],
        "css_custom_properties": _theme_content_mod.resolve_css_custom_properties(resolved),
    }
    return report


@capability("read")
def inspect_manifest(request: ThemeIdRequest) -> ThemeReportResult:
    row = _themes_mod.get_theme(request.conn, request.theme_id)
    report = _row_with_parsed_report(row)
    report = _attach_render_content(report, request.brain_conn)
    return ThemeReportResult(report=report)


@capability("read")
def preview_theme(request: ThemeIdRequest) -> ThemeReportResult:
    """Preview derives from the EXACT persisted content that activation
    applies (T3.27c, Toji's requirement) -- this function reads through the
    SAME `_attach_render_content()` helper `inspect_manifest`/`activate_
    theme` use, which itself resolves through the SAME `cortex.
    theme_content.resolve_package_content()` both call. There is no
    metadata-only preview path left in this module: `preview` is `True`
    only alongside a real `render` payload (or `None` if the theme is
    genuinely not yet renderable -- Nobara's `installed-unrenderable`
    state, never a silently-empty "preview")."""
    row = _themes_mod.get_theme(request.conn, request.theme_id)
    report = _row_with_parsed_report(row)
    report = _attach_render_content(report, request.brain_conn)
    report["preview"] = True
    return ThemeReportResult(report=report)


# ===========================================================================
# Install (`mutate`)
# ===========================================================================


@capability("mutate")
def install_theme(request: ThemePackageRequest) -> ThemeReportResult:
    row = _themes_mod.install_theme(
        request.conn, request.manifest, source=request.source, brain_conn=request.brain_conn
    )
    report = _row_with_parsed_report(row)
    report = _attach_render_content(report, request.brain_conn)
    return ThemeReportResult(report=report)


def _current_revision(conn: Any, repo_root: Any, config: "dict | None") -> int:
    return _profile_mod.resolve_effective_profile(conn, repo_root, config).revision


# ===========================================================================
# Activate / deactivate / revert (`mutate`) -- T3.27d / DESIGN-002: each of
# these three is now the SINGLE owner of one atomic transaction spanning
# both the theme_installations activation-state write and the
# effective_preferences.active_theme write. See module docstring.
# ===========================================================================


@capability("mutate")
def activate_theme(request: ThemeIdRequest) -> ThemeReportResult:
    """At most one theme is ever active at a time (governing §7.2's
    `active_theme` is a single-valued preference) -- deactivates any
    currently-active row FIRST, then activates the requested one, then
    writes the `active_theme` preference to point at it, ALL inside one
    `BEGIN IMMEDIATE`/`COMMIT` this function owns (T3.27d / `DESIGN-002`).

    Failure-injection guarantee: if `request.theme_id` does not exist
    (`ThemeNotFoundError`), or the preference write hits a stale revision
    (`ProfileRevisionConflictError`), or ANY other exception occurs mid-
    sequence, the WHOLE transaction rolls back -- the previously-active
    theme (if any) is unchanged, `content_state`, and every other column,
    exactly as if `activate_theme` had never been called.

    EXPECTED_REVISION AUTO-RESOLUTION (disclosed, narrower than T3.21's own
    explicit client-supplied `expected_revision` optimistic-concurrency
    contract): `ThemeIdRequest` has no `expected_revision` field -- this
    function reads the CURRENT revision immediately before writing rather
    than requiring the caller to track and supply one. A genuine concurrent
    write in the small window between that read and this write still
    raises `ProfileRevisionConflictError` (governing §11.3's own guarantee
    is never bypassed), it is just not caller-suppliable here."""
    conn = request.conn
    conn.execute("BEGIN IMMEDIATE")
    try:
        _themes_mod.deactivate_all(conn)
        _themes_mod.set_activation_state(conn, request.theme_id, "active")
        _profile_mod.update_preference(
            conn,
            request.repo_root,
            request.config,
            scope=_OWNER_SCOPE,
            key="active_theme",
            value=request.theme_id,
            actor=request.actor,
            expected_revision=_current_revision(conn, request.repo_root, request.config),
            _own_transaction=False,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    row = _themes_mod.get_theme(conn, request.theme_id)
    report = _row_with_parsed_report(row)
    report = _attach_render_content(report, request.brain_conn)
    return ThemeReportResult(report=report)


@capability("mutate")
def deactivate_theme(request: ThemeIdRequest) -> ThemeReportResult:
    """Deactivates the requested theme and reverts `active_theme` back to
    the Professional default -- ONLY if that theme was the one currently
    recorded as active (guards against clobbering an unrelated, already-
    changed `active_theme` value with a stale caller's deactivate call).
    T3.27d / `DESIGN-002`: single transaction, same shape as
    `activate_theme` above."""
    conn = request.conn
    conn.execute("BEGIN IMMEDIATE")
    try:
        _themes_mod.set_activation_state(conn, request.theme_id, "installed")
        resolved = _profile_mod.resolve_effective_profile(conn, request.repo_root, request.config)
        if resolved.values.get("active_theme") == request.theme_id:
            _profile_mod.update_preference(
                conn,
                request.repo_root,
                request.config,
                scope=_OWNER_SCOPE,
                key="active_theme",
                value=_PROFESSIONAL_THEME_ID,
                actor=request.actor,
                expected_revision=resolved.revision,
                _own_transaction=False,
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    row = _themes_mod.get_theme(conn, request.theme_id)
    report = _row_with_parsed_report(row)
    report = _attach_render_content(report, request.brain_conn)
    return ThemeReportResult(report=report)


@capability("mutate")
def remove_theme(request: ThemeIdRequest) -> ThemeReportResult:
    """ISS-THEMEREMOVECLASS-9.13.0-P3-001 (USER ruling 2026-10-21, AMD10-155): `mutate`, no longer
    `destructive`. A removed theme is reinstallable from its source, so it does not warrant the
    six-step ceremony, a terminal step-up code or a current-backup gate. The ROUTE
    (`cortex_ui/service/api/themes.py::_remove`) still requires a fresh owner password on top of
    the `mutate` gates (session + CSRF) via `authz.require_fresh_password`; this facade function
    itself takes no password because the facade never sees credentials.

    MF-AMD10-30-01 (P2, CWE-400) / SEC-CORTEXUI-9.13.0-039 remediation:
    forwards `request.brain_conn` into `_themes_mod.remove_theme(...,
    brain_conn=...)` so the module-level orphan-`theme_packages` GC (task
    AMD10-30 item b) is actually reachable from a real request -- before
    this fix, this function called the control module with the old
    two-positional-argument shape and silently dropped `request.brain_conn`
    on the floor even when the caller (the route) supplied one. `request.
    brain_conn` defaults to `None` on `ThemeIdRequest` (unchanged), so a
    caller that omits it (every pre-existing test/call site) gets EXACTLY
    the pre-fix behavior: the control.db row is removed, the brain.db
    content row is left in place -- this is a strictly additive forward,
    never a new requirement."""
    row = _themes_mod.get_theme(request.conn, request.theme_id)
    _themes_mod.remove_theme(request.conn, request.theme_id, brain_conn=request.brain_conn)
    return ThemeReportResult(report=_row_with_parsed_report(row))


@dataclass(frozen=True)
class RevertRequest:
    conn: Any = None  # sqlite3.Connection, already opened against control.db
    repo_root: Any = None  # str | Path
    config: "dict | None" = None
    actor: str = "owner"


@capability("mutate")
def revert_to_professional(request: RevertRequest) -> ThemeReportResult:
    """One-action reversion to Professional Mode (governing design §9.2).
    Deactivates every active `theme_installations` row (never deletes any
    -- reversible, matches `mutate` not `destructive`) and writes
    `active_theme` back to the Professional default. T3.27d / `DESIGN-002`:
    single transaction, same shape as `activate_theme`/`deactivate_theme`
    above -- Professional is the structurally-independent, always-
    resolvable fallback (Megumi §11.3: it never touches `theme_
    installations`/`theme_packages` at all beyond the `deactivate_all()`
    it already performs), so this remains the correct escape hatch even
    when brain.db is locked or a theme's content is otherwise
    unresolvable."""
    conn = request.conn
    conn.execute("BEGIN IMMEDIATE")
    try:
        _themes_mod.deactivate_all(conn)
        resolved = _profile_mod.update_preference(
            conn,
            request.repo_root,
            request.config,
            scope=_OWNER_SCOPE,
            key="active_theme",
            value=_PROFESSIONAL_THEME_ID,
            actor=request.actor,
            expected_revision=_current_revision(conn, request.repo_root, request.config),
            _own_transaction=False,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    return ThemeReportResult(report={"active_theme": resolved.values["active_theme"], "revision": resolved.revision})
