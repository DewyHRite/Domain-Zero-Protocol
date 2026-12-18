"""Facade: Portability domain (governing Sec10 row: consent-gated plaintext
snapshot and encrypted memory export).

Classification (documented judgment, function-level per task ruling):
exports write durable artifacts to disk -- `mutate` by default, not `read`
(conservative: Sec6.3 `read` is "observation with no durable mutation", and
a written export file is a durable change; the mutate class also keeps
CSRF protection on these consent-sensitive paths). Verification is `read`.
Restoring memories writes into the live store, replacing/merging content --
`destructive`. Wired directly to the UI-01e-extracted `cortex.portability`
and the existing `cortex.memory_export`.

RECLASSIFICATION (task T3.15, v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, Tier 3 per Station-3 ruling --
"data-exfiltration-class surface"; flagged prominently for Megumi's Tier-3
review): `export_snapshot` below is now decorated `@capability("break_glass")`
-- BEFORE this task it was `@capability("mutate")`, the module-docstring
default stated above. The governing UI design doc
(docs/superpowers/specs/2026-08-17-nobara-cortexui-train-p1-design.md §2.1)
explicitly classifies this SAME operation `break_glass` -- "the maximal-
exposure action this app can take short of Reset" -- and explicitly flags
that classification, TWICE in that document's own text, as "my design
classification, not a pre-existing backend decision ... exactly the kind of
call Megumi's Tier-3 review should confirm or override before T3.15
implements against it." Reality (standing Megumi duty: "capability class
must match reality at the facade decorators") is that this operation writes
an UNENCRYPTED copy of the owner's ENTIRE Cortex memory to disk, permanently
stripping every protection Cortex's encryption-at-rest otherwise provides
the moment the file exists -- a data-exfiltration risk profile the plain
`mutate` class does not capture, and the exact risk profile the Station-3
Tier-3 ruling on this whole surface was made against. This task's own
implementer (Yuuji) made this reclassification directly, in this facade
module, rather than shipping a known under-protected data-exfiltration
surface while waiting for a review that has not happened yet -- it is a
disclosed, EXPLICITLY REVERSIBLE judgment call (a decorator flip back to
`destructive`/`mutate`, with matching frontend/route changes, if Megumi
overrides it at review), not a silent fait accompli. `export_memories`
(encrypted export) keeps its EXISTING `mutate` classification unchanged --
matches the design's own §2.2 classification exactly (the resulting
artifact still requires the owner's Cortex encryption key to open, a
materially lower risk profile than the plaintext path) -- no reclassification
needed there.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cortex import memory_export as _memory_export
from cortex import portability as _portability

from . import capability


@dataclass(frozen=True)
class PortabilityStatusRequest:
    repo: Path
    data_dir: Path
    cfg: dict


@dataclass(frozen=True)
class PortabilityStatusResult:
    status: dict


@capability("read")
def get_portability_status(request: PortabilityStatusRequest) -> PortabilityStatusResult:
    """Read-only status for the H-Portability screen (task T3.15, NEW this
    task -- no prior Sec10 backend existed for a "status" read; composed
    entirely from already-real, already-audited building blocks, never
    inventing new domain logic): whether the live brain is encryption-
    enabled (drives `check_plaintext_export_allowed`'s consent-gate warning
    on the plaintext path) and the exact absolute destination paths each
    export mode will write to -- so the frontend's consent flows (P1 design
    doc §2.1 step 5 / §2.2 step 2) can show the REAL path before the owner
    confirms, never a placeholder. Performs no filesystem write itself.
    Destinations mirror the existing, already-audited CLI defaults exactly
    (`brain.py::_export`'s own `out = repo / ".protocol-state" / "brain" /
    "cortex-snapshot.md"` default, and `brain.py::_do_memory_export`'s own
    `data_dir / "recovery-exports"` default) -- this task invents no new
    destination convention."""
    enc_enabled = bool((request.cfg.get("encryption") or {}).get("enabled"))
    snapshot_destination = (request.repo / ".protocol-state" / "brain" / "cortex-snapshot.md").resolve()
    memory_export_dir = (request.data_dir / "recovery-exports").resolve()
    return PortabilityStatusResult(
        status={
            "encryption_enabled": enc_enabled,
            "plaintext_snapshot_destination": str(snapshot_destination),
            "encrypted_export_destination_dir": str(memory_export_dir),
        }
    )


@dataclass(frozen=True)
class SnapshotDestinationRequest:
    repo: Path
    out: Path


@dataclass(frozen=True)
class ValidationResult:
    ok: bool


@capability("read")
def validate_snapshot_destination(request: SnapshotDestinationRequest) -> ValidationResult:
    """Destination-path validation (raises on violation) --
    cortex.portability.validate_snapshot_out."""
    _portability.validate_snapshot_out(request.repo, request.out)
    return ValidationResult(ok=True)


@dataclass(frozen=True)
class PlaintextConsentRequest:
    enc_enabled: bool
    plaintext_ok: bool
    out: Path


@capability("read")
def check_plaintext_export_allowed(request: PlaintextConsentRequest) -> ValidationResult:
    """Consent gate for plaintext export (raises on violation) --
    cortex.portability.check_plaintext_export_allowed."""
    _portability.check_plaintext_export_allowed(
        request.enc_enabled, request.plaintext_ok, request.out
    )
    return ValidationResult(ok=True)


@dataclass(frozen=True)
class SnapshotRequest:
    repo: Path
    memories_dir: Path
    out: Path
    enc_enabled: bool
    plaintext_ok: bool


@dataclass(frozen=True)
class SnapshotResult:
    path: Path


@capability("break_glass")
def export_snapshot(request: SnapshotRequest) -> SnapshotResult:
    """Write the consent-gated plaintext snapshot --
    cortex.portability.build_snapshot.

    EMBEDDED VALIDATION (SEC-CORTEXUI-9.13.0-002 remediation, task AMD10-8,
    v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-full-ship, Station 4,
    dispatch group AMD10; Tier 3): this docstring used to read, verbatim,
    "Callers run the two validators above first (as the CLI does); the
    facade does not re-orchestrate them." Megumi's finding named exactly
    that sentence as the defect -- a caller-orchestrated validate-then-
    export call order is a CONVENTION, not a control: any caller (present
    or a future one, or a refactor that simply reorders two lines) that
    invokes this function without first calling
    `validate_snapshot_destination`/`check_plaintext_export_allowed` got a
    silently unvalidated write, with no error and nothing to notice.
    Reproduced directly pre-fix: calling this function with an
    outside-repo `out` and no prior validation succeeded and wrote the
    file (see `tests/cortex_ui/test_facade_portability.py`'s own module
    docstring for the measured reproduction).

    This function now calls `_portability.validate_snapshot_out` and
    `_portability.check_plaintext_export_allowed` ITSELF, unconditionally,
    as the FIRST two statements of its own body, before ever calling
    `_portability.build_snapshot` -- so the guarantee lives inside the
    function that performs the write, not in a convention two OTHER
    functions happen to enforce only if a caller invokes them first. No
    call order, and no future/careless caller, can produce an unvalidated
    export anymore: every path through this function's body passes through
    both checks first, every time, regardless of what (if anything) ran
    before it. `validate_snapshot_destination`/`check_plaintext_export_
    allowed` above remain as standalone facade functions -- callers MAY
    still invoke them first for early/cheap pre-flight rejection (the
    route below keeps doing so, matching this codebase's own established
    "even an already-safe value still gets validated" belt-and-suspenders
    discipline -- see `cortex_ui/service/api/portability.py`'s module
    docstring) -- but doing so is now redundant, not load-bearing: both are
    pure, side-effect-free checks that either raise or no-op identically on
    a second call, so a correct caller that already validates is unaffected
    (same outcome, same exception classes, negligible added cost -- no
    filesystem or network I/O in either check).

    PATTERN (per this task's own dispatch: match `release.go_no_go` rather
    than inventing a second approach): `go_no_go` embeds its trust floor by
    delegating to a domain function (`cortex.release.compute_go_no_go`)
    that ALREADY carries the check internally, so the facade adds nothing
    on top. `cortex.portability.build_snapshot` does NOT embed validation
    itself -- its own docstring still documents "Assumes the output path
    and the plaintext-export consent gate were already validated by the
    caller" -- and that domain module (`cortex/portability.py`, i.e.
    `.protocol-state/brain/cortex/portability.py`) is outside this task's
    file scope (`cortex_ui/facade/portability.py` + its tests only). The
    embedding therefore happens HERE, in this facade function, by calling
    the SAME already-audited domain validators directly and unconditionally
    -- the closest available match to `go_no_go`'s pattern given the scope
    boundary: the check is embedded in the thing that performs the
    sensitive action, never left to a caller's discipline, even though the
    embedding point is one layer up from where `go_no_go`'s equivalent
    lives. This is a disclosed, reasoned divergence in WHERE the check is
    embedded (facade vs. domain layer), not in WHETHER it is embedded.

    `break_glass` (task T3.15 reclassification -- see this module's own
    docstring RECLASSIFICATION section for the full disclosed rationale;
    previously `mutate`). The route wired to this function (`cortex_ui.
    service.api.portability`) is therefore gated by `authz.py`'s full
    four-gate destructive/break_glass model, including a REAL
    `backup_status_checker` -- reusing the SAME `cortex_ui.service.api.
    backup.default_backup_status_checker` instance the T3.6-T3.9 wave
    built, per this codebase's established "one shared implementation, not
    four independently-constructed copies" precedent."""
    _portability.validate_snapshot_out(request.repo, request.out)
    _portability.check_plaintext_export_allowed(
        request.enc_enabled, request.plaintext_ok, request.out
    )
    return SnapshotResult(
        path=_portability.build_snapshot(request.memories_dir, request.out)
    )


@dataclass(frozen=True)
class MemoryExportRequest:
    conn: Any  # sqlite3 connection to the live brain DB
    out_path: Path
    passphrase: str
    data_dir: Path
    install_id: str
    key_generation: str
    schema_version: int


@dataclass(frozen=True)
class MemoryExportResult:
    path: Path


@capability("mutate")
def export_memories(request: MemoryExportRequest) -> MemoryExportResult:
    """Escrow-wrapped encrypted memory export -- cortex.memory_export.export_memories."""
    return MemoryExportResult(
        path=_memory_export.export_memories(
            request.conn,
            request.out_path,
            request.passphrase,
            data_dir=request.data_dir,
            install_id=request.install_id,
            key_generation=request.key_generation,
            schema_version=request.schema_version,
        )
    )


@dataclass(frozen=True)
class VerifyMemoryExportRequest:
    path: Path
    passphrase: str


@dataclass(frozen=True)
class VerifyMemoryExportResult:
    report: dict


@capability("read")
def verify_memory_export(request: VerifyMemoryExportRequest) -> VerifyMemoryExportResult:
    """Verify an export blob without restoring -- cortex.memory_export.verify_memory_export."""
    return VerifyMemoryExportResult(
        report=_memory_export.verify_memory_export(request.path, request.passphrase)
    )


@dataclass(frozen=True)
class RestoreMemoriesRequest:
    store: Any  # cortex.store.Store
    path: Path
    passphrase: str
    embedder: Any  # cortex.embedder.Embedder


@dataclass(frozen=True)
class RestoreMemoriesResult:
    restored: int


@capability("destructive")
def restore_memories(request: RestoreMemoriesRequest) -> RestoreMemoriesResult:
    """Restore memories from an escrow export into the LIVE store --
    cortex.memory_export.restore_memories."""
    return RestoreMemoriesResult(
        restored=_memory_export.restore_memories(
            request.store,
            request.path,
            request.passphrase,
            embedder=request.embedder,
        )
    )
