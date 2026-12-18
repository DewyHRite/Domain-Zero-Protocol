"""cortex_ui.service.api.portability -- `GET /api/v1/portability/status`
(`read`), `POST /api/v1/portability/snapshot/export` (`break_glass`),
`POST /api/v1/portability/memory/export` (`mutate`) (task T3.15, v9.13.0
dzp-train train_20260817T210601Z_cortex-ui-full-ship, plan row 92: "Vault:
Portability (inventory gap, added): snapshot/export, consent-gated per T1.5
design ... consent-flow tests; export-path validation"). Backs the Vault
"Portability" category (T3.10's `vaultCategories.ts` H5: "Plaintext snapshot
/ encrypted export, consent-gated").

**Tier 3** per the train plan's Station-3 ruling (`docs/superpowers/plans/
2026-08-17-cortex-ui-full-ship-train-plan.md` §"open items" ruling 1) --
"data-exfiltration-class surface", superseding the plan table's original
"2-or-3" entry.

Governing docs:
 - `docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-
   design.md` Sec6.3 (capability classes, the four-gate destructive/
   break_glass model), Sec10 (Portability domain: "plaintext snapshot /
   encrypted export, consent-gated").
 - `docs/superpowers/specs/2026-08-17-nobara-cortexui-train-p1-design.md`
   §2 (Portability confirmation-flow design, task T1.5) -- the two-flow
   split this module implements end to end: §2.1 Plaintext Snapshot
   (`break_glass`, full `DestructiveConfirmModal`) / §2.2 Encrypted Export
   (`mutate`, lighter single-consent-checkbox flow).

CAPABILITY-CLASS DETERMINATION AND A DISCLOSED FACADE RECLASSIFICATION
(flagged prominently for Megumi's Tier-3 review -- standing duty 1,
"capability class must match reality at the facade decorators"; verified
directly against the decorators, not assumed): `get_portability_status` is
`read`-class (`@capability("read")`, NEW this task -- see
`cortex_ui/facade/portability.py`'s own docstring). `export_snapshot`
(plaintext snapshot) is now `break_glass`-class -- THIS TASK reclassified
it from its prior `mutate` decoration; see that facade module's own
docstring RECLASSIFICATION section for the full disclosed rationale
(mirrors the P1 design doc's own explicit §2.1 classification and the
Station-3 Tier-3 ruling on this whole surface). `export_memories`
(encrypted export) stays `mutate`-class, unchanged (matches the design's
own §2.2 classification: the resulting artifact still requires the
owner's Cortex encryption key, a materially lower risk profile).

Per the standing Megumi duty this train's dispatch names, `export_snapshot`
therefore composes the shared `DestructiveConfirmModal` on the frontend AND
is enforced server-side by `authz.py`'s own four-gate model, including a
REAL `backup_status_checker` -- reusing the SAME
`cortex_ui.service.api.backup.default_backup_status_checker` instance the
T3.6-T3.9 wave built and `app.state.backup_status_checker` already carries
(never a fifth, independently-constructed copy).

DESTINATION IS SERVER-COMPUTED, NEVER CLIENT-SUPPLIED (disclosed, load-
bearing scope decision for the mandated "export-path validation" test):
NEITHER export route accepts a caller-supplied destination path or
directory at all -- both compute a deterministic destination server-side,
mirroring the ALREADY-AUDITED CLI defaults exactly
(`brain.py::_export`'s own `repo / ".protocol-state" / "brain" /
"cortex-snapshot.md"` for the plaintext path; `brain.py::
_do_memory_export`'s own `data_dir / "recovery-exports" /
f"memory-export-{stamp}.dzpc"` for the encrypted path). This eliminates the
path-traversal/UNC/short-name-aliasing attack surface almost entirely (no
client-controlled path component exists to attack) rather than accepting
an arbitrary owner-typed path and re-deriving a weaker version of the
`backup_id` resolver's own discipline (`cortex_ui/service/api/backup.py::
_resolve_backup_candidate`) for a NEW, never-before-validated input shape.
The plaintext path is STILL re-validated server-side via the existing,
already-audited `cortex.portability.validate_snapshot_out` (SEC-BRAIN-009
path confinement: must stay inside repo, never a protected document, never
inside a source directory or a root core `*.md` file) even though it is
server-computed and therefore provably already safe -- defense in depth,
matching this codebase's own established "even a server-computed value
still gets validated" discipline (the SAME belt-and-suspenders posture
`backup.py`'s own `_resolve_backup_candidate` applies to a WORSE-trusted
client-supplied `backup_id`). `tests/cortex_ui/test_api_portability.py::
TestExportPathValidation` proves the validator itself still rejects every
SEC-BRAIN-009 adversarial class directly (outside-repo, protected-document,
source-directory, root-core-file), even though no route in this module
ever feeds it anything but its own already-safe, server-computed value --
the mandated test's real job (per this task's dispatch: "export-path
validation") is proving the validation DISCIPLINE still holds, not
re-proving that a hardcoded literal is safe.

CONTENT MINIMIZATION (mandated, standing duty 4: "an export must never
carry credential material, session tokens, or the owner verifier"): every
response this module returns carries ONLY a `path` string (the file that
was written) -- never echoes back `password`, `passphrase`, the CSRF
token, or any session/cookie value. Neither export route ever writes the
step-2 `password`/`passphrase` field (used exclusively for
`authorize()`'s own Gate 1 re-verification / `export_memories`'s own
wrapping key, both already-established, already-reviewed uses) into the
snapshot/export FILE content itself -- `build_snapshot`'s own compute
(`cortex.portability`) reads only `memories_dir/*.jsonl`, and
`export_memories`'s own compute (`cortex.memory_export`) reads only the
live `brain.db` connection; neither is ever handed the HTTP request,
headers, cookies, or session object.
`tests/cortex_ui/test_api_portability.py::TestContentMinimization` proves
both response-shape halves directly.

RESOURCE CONSTRUCTION -- INDEPENDENT, NO STORE (mirrors `backup.py`'s/
`encryption.py`'s own precedent): none of the three routes need a
`Store`/`Embedder` -- `PortabilityService` wraps a bare
`(repo, data_dir, cfg)` triple, matching `IndexingService`'s own 4-tuple
shape minus the Store/Embedder half.

AUTHORIZATION (governing Sec6.3): `status` is `read`-class -- Gate 0 only.
`snapshot/export` is `break_glass`-class -- the full four-gate model,
including the REAL `backup_status_checker`. `memory/export` is
`mutate`-class -- Gate 0 + CSRF only.

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_portability.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level for both this
module and its wrapped facade.
"""
from __future__ import annotations

import time as _time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.portability import (
    MemoryExportRequest,
    PlaintextConsentRequest,
    PortabilityStatusRequest,
    SnapshotDestinationRequest,
    SnapshotRequest,
    check_plaintext_export_allowed,
    export_memories,
    export_snapshot,
    get_portability_status,
    validate_snapshot_destination,
)
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize, parse_destructive_confirmation
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.singleflight import LANE_MUTATE, offload_blocking  # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115)

__all__ = [
    "PortabilityService",
    "default_portability_resource_factory",
    "portability_routes",
]

_STATUS_PATH = "/api/v1/portability/status"
_SNAPSHOT_EXPORT_PATH = "/api/v1/portability/snapshot/export"
_MEMORY_EXPORT_PATH = "/api/v1/portability/memory/export"


# ---------------------------------------------------------------------------
# brain.db connection helper -- duplicated from `brain.py::_open_brain_db`
# (per-module self-contained-helper convention, matching `backup.py`'s own
# `_candidate_is_encrypted` duplication precedent).
# ---------------------------------------------------------------------------


def _candidate_is_encrypted(path: Path) -> bool:
    """Duplicated from `brain.py::_candidate_is_encrypted` / `backup.py`'s
    own identically-named private helper -- True when the file does NOT
    start with the SQLite magic header."""
    try:
        with open(path, "rb") as handle:
            return handle.read(16) != b"SQLite format 3\x00"
    except OSError:
        return False


def _open_brain_conn(data_dir: Path):
    """Duplicated from `brain.py::_open_brain_db` -- opens `brain.db` with
    the encryption key if encrypted, else plaintext `sqlite3.connect`.
    Never prompts (`allow_prompt=False`, matching a non-interactive ASGI
    server context -- this route must never block on stdin). Raises
    `FileNotFoundError` if `brain.db` is absent (F2/SEC-CR104-MAJOR: never
    let `sqlite3.connect()` silently create an empty file). Caller is
    responsible for closing the returned connection."""
    import sqlite3 as _sqlite3

    from cortex import crypto as _crypto

    db = Path(data_dir) / "brain.db"
    if not db.exists():
        raise FileNotFoundError(f"brain.db not found at {db}.")
    if _candidate_is_encrypted(db):
        return _crypto.open_encrypted_connection(db, _crypto.resolve_key(data_dir, allow_prompt=False))
    return _sqlite3.connect(str(db))


# ---------------------------------------------------------------------------
# Resource construction -- see module docstring's RESOURCE CONSTRUCTION
# section.
# ---------------------------------------------------------------------------


def default_portability_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], tuple[Path, Path, dict]]":
    """Builds the lazy `(repo, data_dir, cfg)` closure `PortabilityService`
    wraps in a `LazyResolvedResource`. `cortex`/`paths` are imported INSIDE
    the returned closure, matching every sibling route module's lazy-import
    discipline -- simply calling `create_app()` never touches the real
    Cortex data directory; only an actual request that reaches one of this
    module's three routes does."""

    def _build() -> "tuple[Path, Path, dict]":
        from cortex import config as _cfgmod
        from cortex import paths as _paths

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        return repo, data_dir, cfg

    return _build


@dataclass
class PortabilityService:
    """Per-app configuration `create_app()` stores at `app.state.
    portability`, mirroring `BackupService`'s/`EncryptionService`'s own
    `app.state.*` convention."""

    resource: "LazyResolvedResource[tuple[Path, Path, dict]]"


async def _read_json_body(request: Request) -> dict:
    """Duplicated from every sibling route module's own identically-named
    private helper -- see this codebase's established per-module
    self-contained-helper convention."""
    try:
        data = await request.json()
    except Exception as exc:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail=f"malformed JSON body: {exc}"
        ) from None
    if not isinstance(data, dict):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="request body must be a JSON object"
        )
    return data


async def _status(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=get_portability_status)

    service: PortabilityService = request.app.state.portability
    try:
        repo, data_dir, cfg = service.resource.resolve()
        result = get_portability_status(
            PortabilityStatusRequest(repo=repo, data_dir=data_dir, cfg=cfg)
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"status": result.status})


async def _export_snapshot(request: Request) -> JSONResponse:
    """`POST /api/v1/portability/snapshot/export` (`break_glass`-class,
    task T3.15 reclassification -- see module docstring). Body carries
    ONLY the three `DestructiveConfirmModal`-sourced gate fields -- there
    is no operation-specific payload field at all (the destination is
    server-computed, never client-supplied; see module docstring's
    DESTINATION IS SERVER-COMPUTED section).

    `check_plaintext_export_allowed`'s own `plaintext_ok` parameter
    (disclosed judgment call): the CLI's `--plaintext-ok` flag represents
    the owner's explicit consent to export plaintext from an
    encryption-enabled brain anyway. The completed six-gate `break_glass`
    confirmation flow this route requires the owner to have JUST passed
    (fresh password, terminal step-up, typed "EXPORT PLAINTEXT" phrase,
    final acknowledgement) is a strictly STRONGER, more explicit consent
    signal than that single CLI flag -- so this route passes
    `plaintext_ok=True` unconditionally rather than inventing a SECOND,
    redundant consent input the design doc never asked for.
    """
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: PortabilityService = request.app.state.portability
    backup_status_checker: "Callable[[], bool]" = request.app.state.backup_status_checker

    # Full four-gate model (break_glass-class, governing Sec6.3), including
    # the shared REAL backup_status_checker (cortex_ui/service/api/backup.py).
    await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=export_snapshot,
        backup_status_checker=backup_status_checker,
    )

    body = await _read_json_body(request)
    # Re-parsed here purely for defense in depth / consistency with every
    # sibling destructive route -- authorize() already validated the SAME
    # three fields; no operation-specific field exists on this route to
    # additionally extract (see this handler's own docstring).
    parse_destructive_confirmation(body)

    try:
        repo, data_dir, cfg = service.resource.resolve()
        out = (repo / ".protocol-state" / "brain" / "cortex-snapshot.md").resolve()
        # AMD10-8 (SEC-CORTEXUI-9.13.0-002 remediation): export_snapshot now
        # embeds this SAME validate-then-consent-gate check in its own body
        # (see cortex_ui/facade/portability.py::export_snapshot's docstring),
        # so these two calls are no longer load-bearing for correctness --
        # they stay as early/cheap pre-flight rejection, matching this
        # module's own established "even an already-safe value still gets
        # validated" belt-and-suspenders discipline (module docstring).
        validate_snapshot_destination(SnapshotDestinationRequest(repo=repo, out=out))
        enc_enabled = bool((cfg.get("encryption") or {}).get("enabled"))
        check_plaintext_export_allowed(
            PlaintextConsentRequest(enc_enabled=enc_enabled, plaintext_ok=True, out=out)
        )

        # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115, Maki L6): the whole-brain
        # markdown export used to run ON the event loop. The cheap validation
        # above stays on the loop (early rejection, no lane taken); the export
        # itself runs on the app's slow pool as ONE mutate -- uniquely keyed,
        # exclusive of other MUTATE-LANE work (backup/restore/memory-export/
        # Gate 4; lane-local, see singleflight.py) since it writes one fixed
        # path, never run later if the caller gave up while queued.
        #
        # AMD10-115 round 1 (measured: a 0.14 s to 0.39 s loop gap on this
        # route only): `paths.memories_dir()` hardens the directory through
        # `recovery.ensure_owner_only_dir`, which on Windows runs a synchronous
        # `icacls.exe` subprocess. It therefore belongs INSIDE the worker
        # closure, not on the loop before it.
        def _export() -> Any:
            from cortex import paths as _paths

            memories_dir = _paths.memories_dir(repo, cfg, allow_unsafe=False)
            return export_snapshot(
                SnapshotRequest(
                    repo=repo,
                    memories_dir=memories_dir,
                    out=out,
                    enc_enabled=enc_enabled,
                    plaintext_ok=True,
                )
            )

        result = await offload_blocking(
            request, LANE_MUTATE, "snapshot-export", _export, what="snapshot export", mutate=True
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    # CONTENT MINIMIZATION (module docstring): only `path` is echoed --
    # never the password/passphrase, CSRF token, or any session value.
    return JSONResponse({"path": str(result.path)})


async def _export_memories(request: Request) -> JSONResponse:
    """`POST /api/v1/portability/memory/export` (`mutate`-class). Body
    carries `passphrase` -- the operation-specific payload, an ESCROW
    wrapping passphrase for THIS export (matching `brain.py`'s own
    `memory-export` CLI command exactly: a passphrase the owner sets to
    later decrypt this specific artifact, deliberately NOT the Cortex
    owner login password reused elsewhere in this codebase's `destructive`/
    `break_glass` gates -- `mutate`-class carries no password-reverify gate
    at all, per `authz.py::authorize()`'s own Gate model, so this field is
    read directly from the body, never validated against
    `auth.verify_owner_password`)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: PortabilityService = request.app.state.portability

    # Gate 0 + CSRF only (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=export_memories)

    body = await _read_json_body(request)
    passphrase = body.get("passphrase")
    if not isinstance(passphrase, str) or not passphrase:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="passphrase is required")

    try:
        _repo, data_dir, _cfg = service.resource.resolve()

        # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115, Maki L6): the encrypted-DB
        # open (key derivation, keyring) and the export itself used to run ON the
        # event loop. Everything from the output-dir creation on now runs in ONE
        # closure on the app's slow pool, so the sqlite connection is opened, used
        # and closed on the same worker thread. It is ONE mutate: uniquely keyed,
        # LANE-LOCALLY mutually exclusive with backup/restore/snapshot-export/Gate 4
        # (other mutate-lane work only, see the singleflight.py lane header) (two
        # exports in the same second would otherwise race on the same
        # `memory-export-<stamp>.dzpc` name), never run later if the caller gave
        # up while queued.
        def _export() -> Any:
            out_dir = (data_dir / "recovery-exports").resolve()
            out_dir.mkdir(parents=True, exist_ok=True)

            from cortex import recovery as _recovery
            from cortex.store import SUPPORTED_SCHEMA as _SUPPORTED_SCHEMA

            install_id = _recovery.current_install_id(data_dir)
            key_generation = _recovery.current_key_generation(data_dir) or "unknown"
            stamp = _time.strftime("%Y%m%dT%H%M%SZ", _time.gmtime())
            out_path = out_dir / f"memory-export-{stamp}.dzpc"

            conn = _open_brain_conn(data_dir)
            try:
                return export_memories(
                    MemoryExportRequest(
                        conn=conn,
                        out_path=out_path,
                        passphrase=passphrase,
                        data_dir=data_dir,
                        install_id=install_id,
                        key_generation=key_generation,
                        schema_version=int(_SUPPORTED_SCHEMA),
                    )
                )
            finally:
                conn.close()

        result = await offload_blocking(
            request, LANE_MUTATE, "memory-export", _export, what="memory export", mutate=True
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    # CONTENT MINIMIZATION (module docstring): only `path` is echoed --
    # never the passphrase, CSRF token, or any session value.
    return JSONResponse({"path": str(result.path)})


def portability_routes() -> "list[Route]":
    """The portability routes this module contributes to `create_app()`,
    matching every sibling `*_routes() -> list[Route]` convention."""
    return [
        Route(_STATUS_PATH, _status, methods=["GET"]),
        Route(_SNAPSHOT_EXPORT_PATH, _export_snapshot, methods=["POST"]),
        Route(_MEMORY_EXPORT_PATH, _export_memories, methods=["POST"]),
    ]
