"""Load and validate Cortex configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import ctypes
import ctypes.util
import multiprocessing as mp
import os
import re
import signal
import stat
import sys

import yaml

from . import paths


DEFAULT_CONFIG: dict[str, Any] = {
    "model": "BAAI/bge-small-en-v1.5",
    "top_k": 5,
    "max_file_bytes": 6_000_000,  # SEC-CORTEX-003 (v9.3.2): config-driven per-file cap
    # SEC-002 (v9.3.3): positive ALLOWLIST of indexable extensions (defense-in-depth with
    # the existing BINARY_SUFFIXES denylist). Files not in this list are excluded.
    # Empty string key ("") allows extension-less files only when explicitly listed.
    #
    # DESIGN INTENT (v9.3.3): Cortex is NOT a protocol-only index. This default set is
    # deliberately project-agnostic — it spans the mainstream documentation, scripting,
    # config/data, web, and systems languages so Cortex works out-of-the-box for ANY user
    # project, not just the DZP files. Scope (which folders/files are indexed) is separately
    # user-configurable via include_folders / include_code / include_files in brain.config.yaml,
    # and users may add or trim extensions here. Binary formats remain blocked by
    # BINARY_SUFFIXES, oversized files by max_file_bytes, and secrets by contains_secret —
    # so broadening the allowlist does not weaken the trust or secret-scrub guarantees.
    "index_extensions": [
        # Docs / prose
        ".md", ".markdown", ".txt", ".rst", ".adoc",
        # Python
        ".py", ".pyi",
        # Shell / scripting
        ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd",
        # Config / data / serialization
        ".yaml", ".yml", ".json", ".jsonc", ".toml", ".ini", ".cfg", ".conf",
        ".properties", ".xml", ".csv", ".tsv",
        # Web / JS / TS / styles
        ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte",
        ".css", ".scss", ".sass", ".less",
        # JVM / systems languages
        ".go", ".rs", ".c", ".h", ".cpp", ".hpp", ".cc", ".cxx",
        ".java", ".kt", ".kts", ".scala", ".swift",
        # Other languages
        ".rb", ".php", ".pl", ".lua", ".r", ".jl", ".ex", ".exs", ".erl",
        ".clj", ".cljs", ".hs", ".dart", ".groovy",
        # Query / schema / IDL
        ".sql", ".graphql", ".gql", ".proto",
        # Build / infra
        ".gradle", ".cmake", ".mk", ".tf", ".hcl",
        # Markup
        ".tex",
    ],
    # SEC-002 (v9.3.3): per-file chunk cap. 0 = unlimited (no cap). Positive values
    # drop the entire file and emit a warning when the chunk count would exceed this.
    "max_file_chunks": 0,  # 0 = no cap (safe default; can be tightened in config)
    # SCOPE (project-agnostic): these defaults cover a DZP install, but any user project
    # extends them in brain.config.yaml — e.g. include_code: ["src", "lib", "app"] — to index
    # its own source tree. Cortex indexes whatever scope you point it at, not just protocol files.
    # FEAT-RECORDROTATION-9.13.0-001: consumer parity with the shipped
    # brain.config.yaml (tests/brain/test_config_default_parity.py) -- both
    # Cortex archive roots (domain-record-rotate.py archives to
    # .dzp-domain/archive/, file-rotate.py / rotation.py archive to
    # .protocol-state/archive/<key>/) must be in scope by default so a fresh
    # install without a brain.config.yaml override still indexes archives.
    "include_folders": ["protocol", "docs", ".dzp-domain/archive", ".protocol-state/archive"],
    "include_files": [
        "CLAUDE.md",
        "protocol/CLAUDE.md",
        "AI_INSTRUCTIONS.md",
        "README.md",
        ".protocol-state/session_monitor.py",
        ".protocol-state/project_state_manager.py",
        ".protocol-state/troubleshooting_tracker.py",
    ],
    "include_protected": [
        ".protocol-state/dev-notes.md",
        ".protocol-state/security-review.md",
        ".dzp-domain/domain.record.md",
    ],
    "include_reports": [],
    "include_code": ["scripts"],
    "exclude_tokens": [
        "backups",
        "__pycache__",
        "node_modules",
        ".env",
        ".dzp-killswitch",
        "brain.db",
        "cortex-snapshot.md",
        "project-state.json",
        "troubleshooting-history.json",
        ".protocol-state/internal-docs",
        ".protocol-state/stress_tests",
        ".protocol-state/system-update-framework",
        "internal-docs",
        "docs/superpowers",
    ],
    # FEAT-CORTEX-EXCL-001 (v9.4.1): more-specific re-include list that overrides
    # broader exclude_tokens entries.  Matching is on the normalised lowercase
    # relative POSIX path, same basis as exclude_tokens — a path is re-admitted
    # only when it equals an exception entry OR starts with "<entry>/", so partial
    # path-component matches (e.g. "plans-archive" vs "plans") are not widened.
    # All other guards (BINARY_SUFFIXES, index_extensions, max_file_bytes,
    # generated-files, contains_secret at chunk time) still apply to re-admitted
    # files — the exception bypasses only the exclude_tokens sweep.
    "exclude_exceptions": [
        # Re-admit DZP planning documents while keeping the rest of docs/superpowers/
        # (Anthropic skill boilerplate) excluded.
        "docs/superpowers/plans",
    ],
    "chunk": {"md_max_chars": 1200, "code_max_chars": 1500, "overlap": 120},
    # AMD10-82 (ISS-CORTEXINDEXMEM-9.13.0-001): batch_size now doubles as a
    # hard CAP on how many chunks any single embed call receives (see
    # cortex/ingest.py::_flush_windowed), not just a flush TRIGGER.
    # embed_batch_size is forwarded to fastembed's TextEmbedding.embed(...,
    # batch_size=...), overriding fastembed's own internal default of 256
    # documents/ONNX-run -- a smaller value trades throughput for a smaller
    # peak per-call memory ask from the onnxruntime CPU execution provider.
    # Default 32 per the incident's peer-suggested 16-32 range. Documented
    # in docs/guides/DZP_CORTEX.md ("index memory tuning").
    "index": {"batch_size": 64, "embed_batch_size": 32},
    # WI-14 (PLAN-CORTEX-GRAPH-001 Phase 2, v9.6.0): Hybrid retrieval config.
    # query_cache_ttl_seconds: 0 means DISABLED by default (Maki F5 — opt-in).
    # Set > 0 in brain.config.yaml to enable result caching.
    "query_cache_ttl_seconds": 0,
    # rrf_k: Reciprocal Rank Fusion k-constant (TRUE RRF formula, Maki F1).
    # score(rank) = 1 / (rrf_k + rank). Standard default is 60.
    "rrf_k": 60,
    # hybrid_recency_half_life_days: half-life for additive recency bias.
    # A chunk indexed 30 days ago gets half the recency boost of one indexed today.
    "hybrid_recency_half_life_days": 30,
    # bm25_enabled: set False to disable BM25 even when FTS5 is available.
    # Useful for environments where BM25 adds latency without recall benefit.
    "bm25_enabled": True,
    # WI-20 (v9.6.0): cold_start_threshold — brain seed only fires when content_refs
    # count is below this value. Prevents seeding an already-populated index.
    # Set to 0 to disable cold-start seeding entirely.
    "cold_start_threshold": 50,
    # -------------------------------------------------------------------
    # WI-S3-1 (Stage 3 Phase 1, v9.7.0): Storage Elasticity — eviction config.
    # -------------------------------------------------------------------
    # storage_budget_mb: per-install storage cap (in MB). None = unlimited.
    # When set and the DB size exceeds this value after an index run, the
    # eviction engine (_evict_to_budget) is invoked (fail-soft).
    # Must be None or a POSITIVE INTEGER (bool is rejected per SEC-CORTEX-004 pattern).
    "storage_budget_mb": None,
    # compaction_threshold_mb: DB size at which compaction (VACUUM) is considered.
    # Phase 2 (Lever 3) reserved — config key present now for forward compatibility.
    "compaction_threshold_mb": 200,
    # compaction_budget_fraction: fraction of storage_budget_mb to target during compaction.
    # Phase 2 (Lever 4) reserved — config key present now for forward compatibility.
    "compaction_budget_fraction": 0.8,
    # lru_eviction_enabled: opt-in LRU (least-recently-recalled) eviction within tiers.
    # DEFAULT: False — S3-RISK-004 (privacy): last_recalled_at is a new data-collection
    # surface. LRU tracking is disabled by default. Set True to enable recall-hit
    # tracking (last_recalled_at updated after every search) and LRU within-tier ordering.
    "lru_eviction_enabled": False,
    # group_storage_budget_mb: shared-group storage cap (Lever 5 reserved).
    # Phase 2+ only — config key present now for forward compatibility.
    "group_storage_budget_mb": None,
    # backup_retention_count: maximum number of backup files to keep in
    # <data_dir>/backups/.  Oldest brain-*.db files beyond this count are pruned
    # after each new backup.  SEC-CORTEX-ACCESS-009 (v9.7.1).
    "backup_retention_count": 3,
    # SEC-CORTEX-ACCESS-007 (v9.8.0): Encryption-at-rest configuration.
    # enabled: False (default) = plaintext SQLite; True = encrypted via sqlcipher.
    # backend: must be "sqlcipher" when enabled=True.
    # key_env: environment variable name holding the encryption key (base64 or file: ref).
    # kdf: key derivation function parameters (argon2id tuning).
    "encryption": {
        "enabled": False,
        "backend": "sqlcipher",
        "key_env": "DZP_CORTEX_KEY",
        "kdf": {"algorithm": "argon2id", "memory_kib": 65536, "time_cost": 3, "parallelism": 1},
    },
}


def config_path(repo_root: str | Path) -> Path:
    return Path(repo_root) / ".protocol-state" / "brain" / "brain.config.yaml"


LOCAL_LAYER_FILENAME = "brain.config.local.yaml"

# Keys the git-ignored local layer may set. Deliberately only `data_dir`: the layer exists to
# re-point a MOVED repository at its existing data directory, and every further key widens what an
# untracked, unreviewed file can change. In particular it must not be able to switch
# `encryption` off or change `install_group`/`shared_index` (index scope). Add a key here only with
# a written justification and a Tier-3 review.
_LOCAL_LAYER_ALLOWED_KEYS = frozenset({"data_dir"})
_LOCAL_LAYER_MAX_BYTES = 4096
_FILE_ATTRIBUTE_REPARSE_POINT_FLAG = 0x400  # stat.FILE_ATTRIBUTE_REPARSE_POINT; numeric so it exists off Windows too


def local_layer_path(repo_root: str | Path) -> Path:
    return Path(repo_root) / ".protocol-state" / "brain" / LOCAL_LAYER_FILENAME


def _load_local_layer(repo_root: str | Path) -> dict[str, Any]:
    """Read the optional git-ignored local layer; return {} when the file is absent.

    Fails CLOSED (raises ValueError): a present-but-unusable file must never be silently ignored,
    because ignoring it would let the next command create an empty install at the default path.
    The file may be a plain regular file only (no symlink / reparse point), small, a mapping, with
    keys from the allowlist and a `data_dir` that is a literal absolute path to an EXISTING
    directory (a typo must not create a new store).

    "Must already exist" lives here, not in `paths.validate_data_dir`: that function also serves the
    tracked config, the environment override and fresh installs, which legitimately name a
    directory that does not exist yet. The local layer has one purpose, re-pointing at an existing
    store, so only this origin demands it. Error messages never echo the file's values.
    """
    path = local_layer_path(repo_root)
    name = LOCAL_LAYER_FILENAME
    if not os.path.lexists(path):
        return {}
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise ValueError(f"{name} could not be inspected: {exc.__class__.__name__}") from exc
    if stat.S_ISLNK(st.st_mode) or (getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT_FLAG):
        raise ValueError(f"{name} must not be a symlink, junction or other link; refusing to read it")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{name} must be a regular file")
    if st.st_size > _LOCAL_LAYER_MAX_BYTES:
        raise ValueError(f"{name} is too large (limit {_LOCAL_LAYER_MAX_BYTES} bytes)")
    try:
        # utf-8-sig: a leading BOM (Windows editors write one) is accepted and stripped, never
        # fed to YAML; any other undecodable byte still fails closed below.
        loaded = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ValueError(f"{name} could not be read as YAML ({exc.__class__.__name__}); fix or remove it") from exc
    if loaded is None:
        loaded = {}  # empty / comment-only file: caught below as "sets no data_dir" (never silently ignored)
    if not isinstance(loaded, dict):
        raise ValueError(f"{name} must contain a mapping")
    extra = sorted(str(k) for k in loaded if k not in _LOCAL_LAYER_ALLOWED_KEYS)
    if extra:
        raise ValueError(
            f"{name} may only set {sorted(_LOCAL_LAYER_ALLOWED_KEYS)}; not allowed: {extra}"
        )
    if "data_dir" not in loaded:
        raise ValueError(f"{name} is present but sets no data_dir; add it or remove the file")
    raw = loaded["data_dir"]
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{name}: data_dir must be a non-empty string")
    value = raw.strip()
    unexpanded = (
        re.search(r"%[^%\s]+%", value) is not None
        or re.search(r"\$\{?[A-Za-z_]", value) is not None
        or value.startswith("~")
    )
    candidate = Path(value)
    if unexpanded or not candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError(
            f"{name}: data_dir must be a literal absolute path (no %VAR%, $VAR, ~, relative or '..' parts)"
        )
    # Only the drive designator may carry a colon. A colon anywhere else is an NTFS stream form
    # (store:stream, store::$INDEX_ALLOCATION); on POSIX it is simply refused too (fail closed).
    if ":" in os.path.splitdrive(value)[1]:
        raise ValueError(f"{name}: data_dir may contain a colon only in the drive designator (no stream forms)")
    if not candidate.is_dir():
        raise ValueError(f"{name}: data_dir must be an existing directory (it is never created from this file)")
    return {"data_dir": value}


_LOCAL_LAYER_IGNORED_ANNOUNCED: set[str] = set()


def _announce_local_layer_ignored(repo_root: str | Path) -> None:
    """One stderr line per process and layer file: its data_dir was ignored because an install
    group is declared. stderr only (never stdout), so machine-read stdout contracts such as
    `--print-launcher-dir` are untouched. The message names the file, never its values."""
    key = str(local_layer_path(repo_root))
    if key in _LOCAL_LAYER_IGNORED_ANNOUNCED:
        return
    _LOCAL_LAYER_IGNORED_ANNOUNCED.add(key)
    try:
        print(
            f"NOTICE: {key}: its data_dir was ignored because DZP_CORTEX_INSTALL_GROUP is set "
            "(the install group addresses the install; unset it to apply the local layer).",
            file=sys.stderr,
        )
    except (OSError, ValueError):
        pass  # a closed/broken stderr must never fail a config load


def load(repo_root: str | Path, *, allow_unsafe: bool = False) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    path = config_path(repo_root)
    if path.exists():
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ValueError("brain.config.yaml must contain a mapping")
        cfg = _deep_merge(cfg, loaded)

    # Precedence: brain.config.yaml < git-ignored local layer < DZP_CORTEX_DATA_DIR. The local layer
    # is always read and validated (fail closed) even when the environment variable will win.
    # SEC-CORTEXRELOCGUARDGAP-9.13.0-P2-001 (Option A): when DZP_CORTEX_INSTALL_GROUP is set in the
    # environment, the layer's data_dir is IGNORED. A configured data_dir makes paths.data_dir()
    # skip the install group entirely, so the layer (whose only purpose is re-pointing a MOVED
    # repository at its hash-keyed store) would silently send a group-addressed launch to whatever
    # install the layer names. The group addresses the install; the layer has nothing to fix for it.
    # The file is still read and validated first (fail closed), so a malformed layer stays loud.
    local_layer = _load_local_layer(repo_root)
    # CODE-CONFIGGROUPLAYER-9.13.0-P3-001: "declared" is exactly what paths.resolve_install_segment()
    # uses (the env value survives _sanitize_group), so a value like "!!!" or ".." that paths falls
    # back from (to the per-repo hash install) does not suppress the layer here either. config
    # already imports paths, so the one predicate is shared, not copied.
    group_declared = bool(paths._sanitize_group(os.environ.get("DZP_CORTEX_INSTALL_GROUP") or ""))
    if local_layer and group_declared:
        if not os.environ.get("DZP_CORTEX_DATA_DIR"):
            _announce_local_layer_ignored(repo_root)
    else:
        cfg.update(local_layer)

    env_data_dir = os.environ.get("DZP_CORTEX_DATA_DIR")
    if env_data_dir:
        cfg["data_dir"] = env_data_dir

    validate(cfg, repo_root, allow_unsafe=allow_unsafe)
    return cfg


def _deep_merge(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


_REDOS_ADVERSARIAL = "a" * 100 + "!"
_REDOS_TIMEOUT_SECONDS = 0.5  # budget: 500 ms per pattern
# Extra time allotted for the FIRST result in a batch, to absorb interpreter
# cold-start / process-spawn overhead (measured ~hundreds of ms on Windows;
# generous margin for slower/cold CI hosts).
_REDOS_SPAWN_OVERHEAD_SECONDS = 5.0
# Small margin added to every per-pattern read wait beyond the probe's own
# timeout budget, so a pattern that genuinely completes right at the budget
# boundary is not misread as a hang by the parent's read loop.
_REDOS_PROBE_MARGIN_SECONDS = 0.5


# ---------------------------------------------------------------------------
# SEC-REDOSPARENTKILL-9.13.0-P3-001 (CWE-459, USER ruling 2026-09-17: FIX ROW
# BEFORE RELEASE): parent-death propagation for the isolated ReDoS-probe
# grandchild worker. Neither mechanism below is the probe's fail-closed
# safety boundary -- that remains the PARENT's own external kill/timeout in
# `_redos_probe_batch`, completely unaffected by either succeeding or
# failing. Both are defense-in-depth hardening against ONE specific,
# now-measured gap (`SEC-REDOSORPHANTEST-9.13.0-P3-001`,
# `test_orphaned_grandchild_worker_under_outer_harness_hard_kill`):
# `daemon=True`'s cleanup contract is `atexit`-driven and never runs when
# the process that calls `_redos_probe_batch` (in production, the `brain`
# CLI itself, or any `required: true` session-lifecycle Cortex step
# invoking it) is hard-killed (`SIGKILL`/`TerminateProcess`) -- this orphans
# the grandchild worker regardless of whether the primary fix is working
# correctly; the two failure modes are independent, not sequential (see
# `.protocol-state/pending-appends/2026-09-17-megumi-REDOSP3-review.md`
# section 2 for the full argument).
#
# Windows: a Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, created
# and owned by the PARENT (`_win_create_kill_on_close_job_for_pid`). Linux:
# `PR_SET_PDEATHSIG` set by the CHILD itself, first thing inside
# `_redos_worker` (`_posix_set_pdeathsig_and_verify_parent`). macOS has no
# equivalent to either primitive and is NOT covered by this fix -- a hard
# kill of the parent on macOS still orphans the grandchild worker, exactly
# as measured pre-fix on every platform. This is a disclosed, deliberate
# residual, not an oversight: no cross-platform, non-invasive primitive
# exists for macOS matching either guarantee without a compiled helper or a
# materially different isolation design, and this project has no macOS
# CI/dev host to verify one against.
# ---------------------------------------------------------------------------

_WIN_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_WIN_JOBOBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9  # JobObjectExtendedLimitInformation
_WIN_PROCESS_SET_QUOTA = 0x0100
_WIN_PROCESS_TERMINATE = 0x0001

_POSIX_PR_SET_PDEATHSIG = 1  # <linux/prctl.h>


class _WinJobObjectBasicLimitInformation(ctypes.Structure):  # pragma: no cover -- Windows struct layout, exercised indirectly
    """Mirrors Win32 `JOBOBJECT_BASIC_LIMIT_INFORMATION`. Only `LimitFlags`
    is ever set (to `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`); the remaining
    fields must still be present so the structure's size/layout matches what
    `SetInformationJobObject` expects. This structure is never passed to
    `SetInformationJobObject` on its own (see `_WinJobObjectExtendedLimitInformation`
    below and the `SEC-REDOSPARENTKILL-9.13.0-P3-001` diagnosis note ahead of
    `_win_create_kill_on_close_job_for_pid` for why) -- it is embedded as the
    first member of the extended structure, matching the real Win32 layout.
    """

    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _WinIoCounters(ctypes.Structure):  # pragma: no cover -- Windows struct layout, exercised indirectly
    """Mirrors Win32 `IO_COUNTERS`. Never read or written for a value here --
    it exists only because `JOBOBJECT_EXTENDED_LIMIT_INFORMATION` embeds it
    and `SetInformationJobObject` validates the structure's total size
    against what `JobObjectExtendedLimitInformation` expects."""

    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _WinJobObjectExtendedLimitInformation(ctypes.Structure):  # pragma: no cover -- Windows struct layout, exercised indirectly
    """Mirrors Win32 `JOBOBJECT_EXTENDED_LIMIT_INFORMATION`.

    SEC-REDOSPARENTKILL-9.13.0-P3-001 diagnosis (2026-09-18, this resume
    session): the original implementation set `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`
    on a plain `JOBOBJECT_BASIC_LIMIT_INFORMATION` via
    `SetInformationJobObject(..., JobObjectBasicLimitInformation, ...)` (info
    class 2). That call fails with `ERROR_INVALID_PARAMETER` (Win32 error 87)
    -- confirmed directly on this dev host with BOTH the `ctypes.Structure`
    version and a raw hand-packed byte buffer at the documented field offset,
    ruling out a struct-layout bug in this module's own definition. Per
    Win32 documentation for `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`: "This limit
    requires use of a JOBOBJECT_EXTENDED_LIMIT_INFORMATION structure." The
    basic structure/info-class pair used previously cannot legally carry this
    flag at all -- the OS validates the info-class/structure pairing and the
    basic one always rejects it, deterministically, on every Windows version.
    This is a genuine implementation bug in the fix, not an environment
    quirk: reproduced with `JobObjectExtendedLimitInformation` (info class 9)
    and this structure, `SetInformationJobObject` succeeds, and a live-child
    test (spawn, assign, close the job handle) confirmed the child process is
    actually killed by the OS as documented.
    """

    _fields_ = [
        ("BasicLimitInformation", _WinJobObjectBasicLimitInformation),
        ("IoInfo", _WinIoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _win_private_kernel32():  # pragma: no cover -- Windows-only, exercised indirectly via the live test
    """ISS-CTYPESPROTOHYGIENE-9.13.0-001: a PRIVATE `kernel32` for the job-object calls below, with its own
    prototypes -- never `ctypes.windll.kernel32`. That object is shared by the whole process, so setting
    `argtypes`/`restype` on it retyped `OpenProcess` and `CloseHandle` for every other caller (a default-
    prototype caller then passed or received a 32-bit int where a 64-bit HANDLE belongs). `use_last_error=True`
    keeps this thread's error code in ctypes' own copy; read it with `ctypes.get_last_error()`.

    A new instance per call is deliberate (job creation is rare, one per ReDoS probe batch) and keeps tests
    free to substitute `ctypes.WinDLL`."""
    import ctypes.wintypes as wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel32


def _win_create_kill_on_close_job_for_pid(pid: int) -> "tuple[object | None, str | None]":  # pragma: no cover -- Windows-only, exercised indirectly via the live test
    """SEC-REDOSPARENTKILL-9.13.0-P3-001 (Windows): create an anonymous Job
    Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` and assign `pid` (the
    just-spawned ReDoS-probe worker, called by `_redos_probe_batch`
    immediately after `proc.start()`) to it.

    The job HANDLE returned is owned by THIS (parent) process. Windows
    guarantees that when the last handle to a job with this limit flag
    closes -- whether via an explicit `CloseHandle()` (this module's own
    `_win_close_job`, called from `_redos_probe_batch`'s `finally`) or
    automatically by the OS the instant this process itself terminates for
    ANY reason, including an uncatchable `TerminateProcess` that never gives
    this process's own code a chance to run another line -- every process
    still assigned to that job is killed. This is the Windows primitive that
    survives exactly the failure mode `atexit`-driven `daemon=True` cleanup
    cannot.

    Returns `(job_handle_or_None, error_or_None)` and NEVER raises. On ANY
    failure (job creation, limit-info set, process-open, or assignment),
    returns `(None, <reason>)` so the caller falls back to the pre-existing
    terminate()/kill()-only cleanup path -- this hardening is strictly
    additive and must never itself cause a probe that would otherwise
    succeed to be rejected. Windows 8+ supports NESTED job objects, so a
    worker that is already a member of an outer job (VS Code, many CI
    runners, and sandboxed launchers commonly assign one to their own child
    processes) can normally also be assigned to this new job -- but if the
    platform or an outer job's own policy refuses nesting,
    `AssignProcessToJobObject` fails and this function reports that
    honestly rather than silently pretending the hardening is active.
    """
    kernel32 = _win_private_kernel32()

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None, f"CreateJobObjectW failed: {ctypes.WinError(ctypes.get_last_error())}"

    info = _WinJobObjectExtendedLimitInformation()
    info.BasicLimitInformation.LimitFlags = _WIN_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
        job, _WIN_JOBOBJECT_EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(info), ctypes.sizeof(info)
    ):
        err = f"SetInformationJobObject failed: {ctypes.WinError(ctypes.get_last_error())}"
        kernel32.CloseHandle(job)
        return None, err

    proc_handle = kernel32.OpenProcess(_WIN_PROCESS_SET_QUOTA | _WIN_PROCESS_TERMINATE, False, pid)
    if not proc_handle:
        err = f"OpenProcess(pid={pid}) failed: {ctypes.WinError(ctypes.get_last_error())}"
        kernel32.CloseHandle(job)
        return None, err

    try:
        assigned = kernel32.AssignProcessToJobObject(job, proc_handle)
    finally:
        kernel32.CloseHandle(proc_handle)

    if not assigned:
        err = (
            f"AssignProcessToJobObject(pid={pid}) failed: {ctypes.WinError(ctypes.get_last_error())} -- "
            "this process may already be in a job whose policy does not permit nesting"
        )
        kernel32.CloseHandle(job)
        return None, err

    return job, None


def _win_close_job(job: object | None) -> None:  # pragma: no cover -- Windows-only, exercised indirectly
    """Best-effort `CloseHandle` on a job handle from
    `_win_create_kill_on_close_job_for_pid`. Runs from `_redos_probe_batch`'s
    own `finally` cleanup, so this must never raise: closing the job handle
    here (worker already reaped via `proc.terminate()`/`proc.kill()` by the
    time this runs) is the ORDINARY exit path, distinct from -- but relying
    on the same OS guarantee as -- the parent-death case this hardening
    exists for.
    """
    if job is None:
        return
    try:
        _win_private_kernel32().CloseHandle(job)
    except OSError:
        pass


def _job_protection_note(job_error: str | None) -> str:
    """Appended to a timeout-flavored `ValueError` raised by
    `_redos_probe_batch` when Windows Job Object hardening
    (`_win_create_kill_on_close_job_for_pid`) could not be established for
    this probe batch, so the gap is visible in the error text itself rather
    than only in a log a caller might not be watching. Never appended to the
    `proc.start()` failure path (no job attempt is made before a worker
    exists) or the per-pattern `"error"` status path (unrelated to timing).
    Always `""` when `job_error` is `None` -- including on every
    non-Windows platform, where `job_error` is never set at all.
    """
    if not job_error:
        return ""
    return (
        " [SEC-REDOSPARENTKILL-9.13.0-P3-001: Windows Job Object parent-kill "
        f"hardening could not be established for this probe batch ({job_error}). "
        "This does NOT weaken the fail-closed guarantee above -- the pattern was "
        "still rejected because it could not be verified safe in time. It means "
        "that if THIS process itself is hard-killed before the cleanup above runs, "
        "the isolated worker process may survive as an orphan rather than being "
        "killed automatically.]"
    )


def _posix_set_pdeathsig_and_verify_parent(expected_parent_pid: "int | None") -> None:  # pragma: no cover -- POSIX-only, exercised indirectly via the isolated child
    """SEC-REDOSPARENTKILL-9.13.0-P3-001 (Linux): ask the kernel to send this
    process `SIGKILL` the instant its CURRENT parent dies, for ANY reason
    including an uncatchable `SIGKILL` of the parent itself --
    `daemon=True`'s `atexit`-driven cleanup never runs under such a kill,
    which is exactly the gap this closes. `PR_SET_PDEATHSIG` is
    Linux-specific; there is no POSIX-portable or macOS equivalent (see the
    residual note above this section).

    Race window: only this process itself can call `prctl` on itself, so
    there is an unavoidable window between `spawn()` returning in the parent
    and this call actually landing here, during which the ORIGINAL intended
    parent could already have died (and been reaped, re-parenting this
    process to init/PID 1 or a subreaper). `PR_SET_PDEATHSIG` fires
    relative to whatever process is this process's parent AT THE MOMENT this
    call executes -- if that is already the wrong process, arming the death
    signal against it provides no real safety guarantee for this worker. The
    `os.getppid() != expected_parent_pid` check immediately after the
    `prctl` call catches exactly that already-orphaned-before-prctl window:
    if the expected parent is gone by the time we can check, self-terminate
    immediately (`os._exit`, not `sys.exit` -- no Python-level cleanup is
    safe to run in an already-orphaned isolated worker) rather than proceed
    as though isolation were still intact.

    Best-effort: any failure to load libc or call `prctl` (never expected on
    a genuine Linux host, but must never itself turn a working probe into a
    crash) is swallowed and treated as this hardening being unavailable --
    the pre-existing fail-closed pattern-safety guarantee (the PARENT's own
    external kill/timeout in `_redos_probe_batch`) is completely unaffected
    either way.
    """
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        libc.prctl(_POSIX_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    except (OSError, AttributeError):
        pass

    if expected_parent_pid is not None and os.getppid() != expected_parent_pid:
        os._exit(1)


def _redos_worker(
    patterns: dict[str, str],
    conn: "mp.connection.Connection",
    expected_parent_pid: "int | None" = None,
) -> None:  # pragma: no cover
    """SEC-GRAPH-009: runs INSIDE the isolated OS child process spawned by
    `_redos_probe_batch`. Never called directly by `validate()`.

    SEC-REDOSPARENTKILL-9.13.0-P3-001: on Linux, the VERY FIRST thing this
    function does (before anything else, including the `regex` import
    attempt below) is arm `PR_SET_PDEATHSIG` against `expected_parent_pid`
    via `_posix_set_pdeathsig_and_verify_parent` -- see that function's own
    docstring for the full mechanism and race-window handling. On Windows,
    the equivalent hardening (a Job Object) is entirely PARENT-side
    (`_win_create_kill_on_close_job_for_pid`, called from
    `_redos_probe_batch`); this function does nothing extra there.

    Isolation is provided entirely by the PARENT's external kill of this
    process on timeout (`_redos_probe_batch`) -- this function does NOT
    implement its own in-process timeout, because no in-process timeout
    mechanism can be trusted for this hang class (root-caused in
    `.protocol-state/pending-appends/2026-09-17-yuuji-REDOSPROBEHANG-rootcause.md`
    section 1: CPython's GIL is held by a runaway catastrophic-backtracking
    `re` match and is never released for any in-process watchdog -- thread,
    `threading.Timer`, `signal.alarm` -- to act on).

    `regex`, if importable, is used purely as an internal speed optimization:
    its own genuine `timeout=` kwarg gives a faster, cleaner per-pattern
    signal than waiting for the parent's external kill, but it is NEVER a
    determinant of whether isolation applies (Megumi Tier-3 plan review
    section 2.1) -- with or without `regex`, the parent's kill is the actual
    safety boundary.

    Reports each pattern's outcome over `conn` incrementally, in `patterns`
    iteration order, as soon as that pattern's probe completes -- this is
    what lets the parent attribute a kill to the specific pattern that was
    in flight (Megumi section 2.7 binding condition).

    IPC channel is a `multiprocessing.Pipe` `Connection`, NOT a
    `multiprocessing.Queue` (ISS-REDOSPROBEHANG-9.13.0-001 review follow-up,
    found by `test_per_pattern_attribution_under_batching`): `Queue.put()` is
    ASYNCHRONOUS -- it hands the item to an internal buffer that a separate
    background feeder thread later pickles and writes to the underlying
    pipe. That feeder thread needs the GIL to run. If this function's main
    thread calls a catastrophically-backtracking `re.match()` immediately
    after `put()`-ing a benign pattern's "ok" result, the SAME GIL-starvation
    mechanism that causes the original hang (section 1 above) can also
    starve the feeder thread before it ever flushes that "ok" message to the
    pipe -- so the parent never sees it, and misattributes the rejection to
    the wrong (already-confirmed-safe) pattern. `Connection.send()` performs
    a direct, synchronous OS-level write in the CALLING thread itself (no
    feeder thread, no second thread that needs its own GIL turn), so by the
    time `send()` returns the data has already left this process -- immune
    to this race regardless of what the next line of code does to the GIL.

    `_DZP_CORTEX_REDOS_TESTONLY_NO_REGEX` (test-only internal seam, NOT a
    `DZP_ALLOW_*` protocol override): if set in this process's environment,
    skips the `import regex` attempt even when the package is genuinely
    installed, so tests can deterministically exercise the stdlib-only path
    without needing an actual regex-free interpreter. Only affects this
    isolated child; never read anywhere else.

    `_DZP_CORTEX_REDOS_TESTONLY_PID_FILE` (test-only internal seam, same
    shape and threat model as the seam above, NOT a `DZP_ALLOW_*` protocol
    override; added for `SEC-REDOSORPHANTEST-9.13.0-P3-001`): if set in this
    process's environment, this function writes its own `os.getpid()` to the
    named file, immediately after the ready handshake below and before
    probing any pattern. This process is the ONLY thing that knows its own
    PID, so this is the sole way a test observing this child from the
    outside (e.g. a harness whose OWN parent hard-kills the harness before
    it can report anything) can learn which OS process to check for survival
    / reap. Read via plain `os.environ.get(...)`; the write is best-effort
    (`OSError` is swallowed) so this instrumentation can never itself turn a
    successful probe into a failure. Cannot be set through
    `entity_extraction_patterns` config content, only through the actual OS
    process environment this child inherits from its parent at spawn time --
    identical reasoning to `_DZP_CORTEX_REDOS_TESTONLY_NO_REGEX` above.

    Ready handshake: sends `("__READY__", "ok")` over `conn` BEFORE probing
    any pattern (but after the one-time `regex` import attempt, so that
    import's cost is covered by the parent's spawn budget rather than
    squeezed into the first pattern's much tighter per-pattern budget). The
    parent (`_redos_probe_batch`) waits for this signal using the FULL
    spawn-overhead budget before starting any per-pattern timing, so a cold
    or contended host that merely takes a while to get this child running
    is never misreported as "pattern N exceeded its 0.5s timeout" -- that
    message is now reserved for a genuine per-pattern probe timeout that
    happens after the child is confirmed alive and running.
    """
    if sys.platform.startswith("linux"):
        # SEC-REDOSPARENTKILL-9.13.0-P3-001: must be the very first thing this
        # function does -- see _posix_set_pdeathsig_and_verify_parent's own
        # docstring. There is no useful isolation boundary left to preserve
        # if the intended parent is already gone by the time we get here.
        _posix_set_pdeathsig_and_verify_parent(expected_parent_pid)

    import re as _re

    _regex = None
    if not os.environ.get("_DZP_CORTEX_REDOS_TESTONLY_NO_REGEX"):
        try:
            import regex as _regex  # type: ignore[import]
        except ImportError:
            _regex = None

    # Ready handshake (see docstring): signal BEFORE probing any pattern, so
    # the parent's per-pattern timeout budgets start only once this child is
    # actually alive and about to begin probing -- not still inside process
    # spawn-up or the one-time `regex` import above.
    conn.send(("__READY__", "ok"))

    _pid_file = os.environ.get("_DZP_CORTEX_REDOS_TESTONLY_PID_FILE")
    if _pid_file:
        try:
            Path(_pid_file).write_text(str(os.getpid()), encoding="utf-8")
        except OSError:
            pass  # best-effort test instrumentation; must never affect probe outcome

    for entity_type, pattern_str in patterns.items():
        try:
            if _regex is not None:
                try:
                    _regex.match(pattern_str, _REDOS_ADVERSARIAL, timeout=_REDOS_TIMEOUT_SECONDS)
                except TimeoutError:
                    # SEC-GRAPH-009 Bug B fix: `regex.match(..., timeout=...)`
                    # raises the BUILTIN TimeoutError on expiry -- the `regex`
                    # module has no `TimeoutError` attribute of its own.
                    conn.send((entity_type, "timeout"))
                    continue
            else:
                # No `regex` available: plain, un-timed match. A
                # catastrophic pattern hangs THIS child indefinitely -- by
                # design, the parent's external kill is the only thing that
                # bounds this, never anything in this function.
                _re.compile(pattern_str).match(_REDOS_ADVERSARIAL)
            conn.send((entity_type, "ok"))
        except Exception as exc:  # noqa: BLE001 -- report every outcome, never crash silently
            conn.send((entity_type, "error", repr(exc)))
    conn.send(("__DONE__", "ok"))


def _redos_probe_batch(patterns: dict[str, str]) -> None:
    """SEC-GRAPH-009: probe every `entity_extraction_patterns` entry for
    catastrophic backtracking inside ONE isolated OS child process.

    Design (Megumi Tier-3 plan review, `ISS-REDOSPROBEHANG-9.13.0-001`,
    2026-09-17, `@approved-with-conditions`): OS-process isolation is the
    SOLE isolation boundary, on every platform, regardless of whether the
    third-party `regex` package happens to be installed. No in-process
    timeout mechanism can bound a catastrophically-backtracking stdlib `re`
    match -- only OS-level process termination, which needs no cooperation
    from the hung code, can guarantee termination. See `_redos_worker`'s
    docstring for the full mechanism.

    Fails CLOSED (binding condition, non-negotiable): if the worker cannot
    be started at all, or any pattern is not confirmed safe before the
    parent's own kill, that pattern -- and any pattern not yet reached in
    this batch -- is rejected with ValueError. A security guard that
    silently runs a pattern unbounded when its enforcement mechanism is
    unavailable is not providing the guarantee its own name claims.

    Injection-safe (binding condition): the pattern dict is passed to the
    child as pickled `multiprocessing` DATA (`args=`), never interpolated
    into a shell/`-c` command string.

    Worker lifecycle (binding condition): the child is `daemon=True` (OS
    reclaims it if this parent itself dies unexpectedly) and is always
    `terminate()`d then `join()`ed -- escalating to `kill()` + another
    `join()` if still alive -- in a `finally` block, so no worker process
    outlives this function. Both ends of the pipe are explicitly `close()`d
    afterwards as well.

    IPC channel is a `multiprocessing.Pipe(duplex=False)`, NOT a
    `multiprocessing.Queue` (ISS-REDOSPROBEHANG-9.13.0-001 review follow-up
    -- see `_redos_worker`'s docstring for the full mechanism): `Queue`'s
    `put()` is asynchronous via a background feeder thread that itself needs
    the GIL to flush data to the pipe, so a GIL-starving match immediately
    after a `put()` can silently drop that message before it is ever
    written -- reproduced directly by
    `test_per_pattern_attribution_under_batching` (a benign pattern's "ok"
    result was lost because the very next pattern in the same batch hung).
    `Connection.send()` performs a synchronous, direct write in the calling
    thread with no separate thread involved, closing this race.

    Ready handshake (binding condition, ISS-REDOSPROBEHANG-9.13.0-001 review
    follow-up): the parent waits for the child's `("__READY__", "ok")`
    signal, using the FULL spawn-overhead budget, before starting ANY
    per-pattern timing. Without this, a cold/contended host that merely
    takes a while to get the child running could exhaust the (generous, but
    still finite) first-pattern budget and be fail-closed-rejected with a
    message claiming "exceeded 0.5s" on a pattern that was never actually
    probed -- honest, but misleading about *why*. If the child never signals
    ready at all, EVERY pattern in the batch is rejected with a message that
    explicitly says this is NOT a per-pattern timeout finding.

    Frozen/packaged-executable note (SEC-REDOSFROZEN-9.13.0-P3-001, CWE-1053;
    tracked ahead of the P6 packaging phase, Megumi Tier-3 re-review
    2026-09-17): `ctx = mp.get_context("spawn")` below is UNCONDITIONAL on
    every platform (see `_redos_worker`'s docstring for why `fork()` is
    never used). Under today's UNFROZEN interpreter -- true for every one of
    this project's current CLI entry points (`brain.py:3259`,
    `cortex_trigger.py:1986`, `dzp.py:368`, each already guarded by
    `if __name__ == "__main__":`) -- `spawn` re-execs `sys.executable`
    itself (a real `python(.exe)` interpreter binary) with a
    multiprocessing-internal bootstrap argv, which only needs `cortex.config`
    to be importable to reconstruct the pickled `_redos_worker` target; it
    never re-invokes any entry point's own `main()`/argument-parsing logic.
    This is confirmed safe today.

    Under a FUTURE frozen/one-file build (PyInstaller or equivalent,
    targeted at P6), this changes: `sys.executable` there IS the frozen
    application binary itself, so `spawn` re-launches THAT binary with the
    bootstrap argv. Per CPython's own `multiprocessing` programming
    guidelines, a frozen entry point MUST call
    `multiprocessing.freeze_support()` as the very first statement inside
    its `if __name__ == "__main__":` block -- `freeze_support()` recognizes
    the multiprocessing bootstrap argv and dispatches straight to the
    internal child-worker path BEFORE the frozen app's own `main()` would
    otherwise run again. A bare `if __name__ == "__main__":` guard, by
    itself, is necessary but NOT sufficient for a frozen build: the guard
    only prevents re-running `main()` on a plain re-IMPORT of the script; a
    frozen bootloader re-EXECUTES the whole frozen binary, and without
    `freeze_support()` intercepting that specific re-exec first, the app can
    recursively relaunch itself. `freeze_support()` is a documented no-op on
    an unfrozen interpreter, so calling it now in the three entry points
    above would be harmless -- but doing so is a change to those three
    files, outside this isolated-probe module's own scope, and is left here
    as an explicit RECOMMENDATION for whoever owns the P6 packaging phase
    (see `.protocol-state/pending-appends/2026-09-17-yuuji-REDOSP3-followup.md`
    for the full reasoning) rather than made preemptively in this lane.
    Whoever adds a frozen build target MUST add
    `multiprocessing.freeze_support()` to that build's entry point before
    shipping it; this probe's own isolation design (unconditional `spawn`,
    `_redos_worker` living in a plain, side-effect-free-on-import module
    rather than any `__main__`-run script) already does everything on THIS
    module's side that a frozen build will need.

    Parent-death propagation (SEC-REDOSPARENTKILL-9.13.0-P3-001, CWE-459,
    USER ruling 2026-09-17: FIX ROW BEFORE RELEASE; see the module-level
    comment block above `_redos_worker` for the full design): a hard kill of
    THIS function's own caller no longer merely orphans the worker.
    Immediately after `proc.start()` below, on Windows, this function
    creates a `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` Job Object and assigns
    the worker to it (`_win_create_kill_on_close_job_for_pid`) -- the OS
    itself kills the worker the instant this process's own handle to that
    job closes, including automatically when this process is
    `TerminateProcess`d. On Linux, `_redos_worker` arms
    `PR_SET_PDEATHSIG(SIGKILL)` against this process's pid as the very first
    thing it does, before anything else. Both are additive hardening on top
    of -- never a substitute for -- the fail-closed guarantee above, which
    does not depend on either succeeding. If Job Object creation fails
    (e.g. an outer job whose policy refuses nesting), this function does
    NOT fail the probe: it falls back to the pre-existing terminate()/
    kill()-only cleanup and records the reason via `_job_protection_note`,
    surfaced only inside a timeout-flavored `ValueError` if one is later
    raised. macOS has neither primitive and is not covered (disclosed
    residual, see the module-level comment above).
    """
    if not patterns:
        return  # SEC-GRAPH-009 fast path: never spawn when nothing to probe.

    ctx = mp.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    proc = ctx.Process(
        target=_redos_worker, args=(patterns, child_conn, os.getpid()), daemon=True
    )
    try:
        proc.start()
    except Exception as exc:
        parent_conn.close()
        child_conn.close()
        raise ValueError(
            "entity_extraction_patterns: could not verify pattern safety — the "
            f"isolated ReDoS probe worker failed to start ({exc!r}). Rejecting "
            "all patterns in this batch as a fail-closed precaution (SEC-GRAPH-009)."
        ) from exc
    # The child's end is only meaningful inside the child process (it was
    # duplicated across the fork/spawn boundary) -- close this parent's
    # reference to it so the parent's own `poll()` correctly observes EOF if
    # the child exits/dies instead of blocking on a handle the child no
    # longer needs from the parent's side.
    child_conn.close()

    # SEC-REDOSPARENTKILL-9.13.0-P3-001 (Windows only): best-effort
    # defense-in-depth hardening, ON TOP OF (never a substitute for) the
    # fail-closed guarantee below -- see _win_create_kill_on_close_job_for_pid's
    # docstring. job_error is recorded, never raised here; it is surfaced
    # only if a timeout-flavored ValueError is raised further down.
    job_handle = None
    job_error: str | None = None
    if sys.platform == "win32":
        try:
            job_handle, job_error = _win_create_kill_on_close_job_for_pid(proc.pid)
        except Exception as exc:  # noqa: BLE001 -- this hardening must never crash the probe itself
            job_handle, job_error = None, f"unexpected error creating Job Object: {exc!r}"

    # SEC-REDOSPARENTKILL-9.13.0-P3-001 (diagnostic seam, test-only): a hard
    # kill of THIS process (the harness, in the outer-hard-kill test) never
    # gives the code below -- or the eventual `job_note`-bearing ValueError
    # -- a chance to run, so that test has NO channel to observe whether Job
    # Object creation actually succeeded. Same shape/threat-model as the
    # existing `_DZP_CORTEX_REDOS_TESTONLY_PID_FILE` seam: env-gated,
    # best-effort, cannot be set via config content, written BEFORE the poll
    # loop begins so a hard kill during the poll still leaves this file
    # behind for the test to read afterward.
    _job_diag_file = os.environ.get("_DZP_CORTEX_REDOS_TESTONLY_JOB_FILE")
    if _job_diag_file:
        try:
            Path(_job_diag_file).write_text(
                f"job_error={job_error!r} job_handle={'set' if job_handle is not None else 'None'} "
                f"platform={sys.platform} proc_pid={proc.pid}",
                encoding="utf-8",
            )
        except OSError:
            pass

    items = list(patterns.items())
    completed: dict[str, tuple] = {}
    worker_ready = False
    try:
        try:
            if parent_conn.poll(_REDOS_SPAWN_OVERHEAD_SECONDS):
                ready_item = parent_conn.recv()
                worker_ready = ready_item[0] == "__READY__"
        except (EOFError, OSError):
            worker_ready = False

        if worker_ready:
            for entity_type, _pattern_str in items:
                timeout = _REDOS_TIMEOUT_SECONDS + _REDOS_PROBE_MARGIN_SECONDS
                try:
                    if not parent_conn.poll(timeout):
                        break  # this (or an earlier) pattern is the culprit — handled below
                    item = parent_conn.recv()
                except (EOFError, OSError):
                    break  # worker died mid-batch — handled below, fail closed
                if item[0] == "__DONE__":
                    break
                completed[item[0]] = item
    finally:
        proc.terminate()
        proc.join(timeout=2.0)
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=2.0)
        parent_conn.close()
        if job_handle is not None:
            _win_close_job(job_handle)

    job_note = _job_protection_note(job_error)

    if not worker_ready:
        raise ValueError(
            "entity_extraction_patterns: could not verify pattern safety — the "
            f"isolated ReDoS probe worker did not signal ready within "
            f"{_REDOS_SPAWN_OVERHEAD_SECONDS}s (cold interpreter start, host "
            "contention, or the worker crashed before initializing). Rejecting "
            "all patterns in this batch as a fail-closed precaution (SEC-GRAPH-009). "
            "This is NOT a per-pattern ReDoS timeout finding — no pattern was "
            "actually probed." + job_note
        )

    for entity_type, pattern_str in items:
        outcome = completed.get(entity_type)
        if outcome is None:
            raise ValueError(
                f"entity_extraction_patterns[{entity_type!r}]: pattern rejected — "
                f"could not be verified safe before the isolated ReDoS probe worker "
                f"was terminated (either this pattern's adversarial-input probe "
                f"exceeded {_REDOS_TIMEOUT_SECONDS}s, or an earlier pattern in this "
                f"batch did and the worker was killed before reaching this one). "
                f"Avoid unbounded quantifiers on wide character classes (e.g. (a+)+ "
                f"or (.*)* style). Pattern: {pattern_str!r}" + job_note
            )
        status = outcome[1]
        if status == "timeout":
            raise ValueError(
                f"entity_extraction_patterns[{entity_type!r}]: pattern rejected — "
                f"ReDoS heuristic probe exceeded {_REDOS_TIMEOUT_SECONDS}s timeout on "
                f"adversarial input. Avoid unbounded quantifiers on wide character "
                f"classes (e.g. (a+)+ or (.*)* style). Pattern: {pattern_str!r}" + job_note
            )
        if status == "error":
            raise ValueError(
                f"entity_extraction_patterns[{entity_type!r}]: pattern rejected — "
                f"the ReDoS probe worker raised an unexpected error while checking "
                f"this pattern: {outcome[2]}. Pattern: {pattern_str!r}"
            )
        # status == "ok" — pattern passed the probe.


def validate(cfg: dict[str, Any], repo_root: str | Path | None = None, *, allow_unsafe: bool = False) -> None:
    if not isinstance(cfg.get("model"), str) or not cfg["model"].strip():
        raise ValueError("model must be a non-empty string")
    if int(cfg.get("top_k", 0)) <= 0:
        raise ValueError("top_k must be positive")
    # SEC-CORTEX-004 (v9.3.2): reject non-positive / non-int / bool max_file_bytes.
    # bool is a subclass of int, so it must be rejected explicitly.
    mfb = cfg.get("max_file_bytes", DEFAULT_CONFIG["max_file_bytes"])
    if isinstance(mfb, bool) or not isinstance(mfb, int) or mfb <= 0:
        raise ValueError("max_file_bytes must be a positive integer")
    # SEC-CORTEX-ACCESS-007 (v9.8.0): validate encryption config block.
    enc = cfg.get("encryption", DEFAULT_CONFIG["encryption"])
    if not isinstance(enc, dict):
        raise ValueError("encryption must be a mapping")
    if enc.get("enabled") and enc.get("backend") != "sqlcipher":
        raise ValueError("encryption.backend must be 'sqlcipher' when encryption.enabled is true")
    for key in ("include_folders", "include_files", "include_protected", "include_reports", "include_code", "exclude_tokens"):
        if not isinstance(cfg.get(key), list):
            raise ValueError(f"{key} must be a list")
    # FEAT-CORTEX-EXCL-001 (v9.4.1): validate exclude_exceptions list.
    ee = cfg.get("exclude_exceptions", DEFAULT_CONFIG["exclude_exceptions"])
    if not isinstance(ee, list):
        raise ValueError("exclude_exceptions must be a list")
    if not all(isinstance(e, str) for e in ee):
        raise ValueError("exclude_exceptions entries must all be strings")
    # SEC-EXCL-001 (P3): exclude_exceptions match the normalised relative POSIX path,
    # so absolute / drive-rooted / UNC / leading-separator / ".."-traversal entries can
    # never legitimately match. They were accepted silently (functionally inert) — instead
    # fail closed at load time (OWASP A05 / CWE-1284) naming the offending entry.
    for e in ee:
        if e.startswith("/") or e.startswith("\\"):
            raise ValueError(
                f"exclude_exceptions entry must be a relative path, not absolute/rooted: {e!r}"
            )
        if len(e) >= 2 and e[1] == ":" and e[0].isalpha():
            raise ValueError(
                f"exclude_exceptions entry must be a relative path, not a drive-rooted path: {e!r}"
            )
        if ".." in e.replace("\\", "/").split("/"):
            raise ValueError(
                f"exclude_exceptions entry must not contain a '..' path-traversal segment: {e!r}"
            )
    # SEC-002 (v9.3.3): validate extension allowlist and chunk cap.
    ie = cfg.get("index_extensions", DEFAULT_CONFIG["index_extensions"])
    if not isinstance(ie, list):
        raise ValueError("index_extensions must be a list")
    # SEC-CORTEX-DIAG-002 (v9.3.3): fail at load time on non-string entries rather
    # than crashing later in _safe_candidate when ext.lower() hits a non-str.
    if not all(isinstance(ext, str) for ext in ie):
        raise ValueError("index_extensions entries must all be strings")
    mfc = cfg.get("max_file_chunks", DEFAULT_CONFIG["max_file_chunks"])
    if isinstance(mfc, bool) or not isinstance(mfc, int) or mfc < 0:
        raise ValueError("max_file_chunks must be a non-negative integer (0 = unlimited)")
    chunk = cfg.get("chunk")
    if not isinstance(chunk, dict):
        raise ValueError("chunk must be a mapping")
    index = cfg.get("index")
    if not isinstance(index, dict) or int(index.get("batch_size", 0)) <= 0:
        raise ValueError("index.batch_size must be positive")
    # AMD10-82 (ISS-CORTEXINDEXMEM-9.13.0-001): validate embed_batch_size the
    # same way as batch_size -- positive int, bool explicitly rejected (bool
    # is an int subclass, SEC-CORTEX-004 pattern).
    ebs = index.get("embed_batch_size", DEFAULT_CONFIG["index"]["embed_batch_size"])
    if isinstance(ebs, bool) or not isinstance(ebs, int) or ebs <= 0:
        raise ValueError("index.embed_batch_size must be a positive integer")
    if cfg.get("data_dir") and repo_root is not None:
        paths.validate_data_dir(Path(str(cfg["data_dir"])), repo_root, allow_unsafe=allow_unsafe)
    # WI-S3-1 (v9.7.0): validate storage elasticity keys.
    # storage_budget_mb: None (unlimited) or a positive integer (not bool, not 0, not negative).
    smb = cfg.get("storage_budget_mb", DEFAULT_CONFIG["storage_budget_mb"])
    if smb is not None:
        # bool is a subclass of int — reject it explicitly (SEC-CORTEX-004 pattern).
        if isinstance(smb, bool) or not isinstance(smb, int) or smb <= 0:
            raise ValueError(
                "storage_budget_mb must be None (unlimited) or a positive integer; "
                f"got {smb!r}"
            )
    # lru_eviction_enabled: must be a plain bool.
    lru = cfg.get("lru_eviction_enabled", DEFAULT_CONFIG["lru_eviction_enabled"])
    if not isinstance(lru, bool):
        raise ValueError(
            f"lru_eviction_enabled must be a bool (True/False); got {type(lru).__name__!r}"
        )
    # SEC-UNIFIED-003 (P2, WI-22): entity_extraction_patterns config-override validation.
    # At validate() time, attempt re.compile() on each override pattern and catch re.error.
    # Reject invalid patterns with a clear error message to prevent ReDoS/injection at ingest.
    # Pattern values must be valid Python regex strings; keys are entity type names (strings).
    #
    # SEC-GRAPH-009 (v9.6.0; isolation redesign 2026-09-17, ISS-REDOSPROBEHANG-9.13.0-001):
    # After the syntax check, every pattern in this config is probed together, in ONE
    # isolated OS child process (_redos_probe_batch), against a fixed adversarial string
    # ("a" * 100 + "!") to detect catastrophic-backtracking (ReDoS) patterns before they
    # can be used at ingest time. OS-process isolation is the sole safety boundary — see
    # _redos_probe_batch's docstring — and the probe is skipped entirely (zero cost) when
    # no entity_extraction_patterns are configured, which is the overwhelming common case
    # (config.load() runs unconditionally on every `brain` CLI invocation).
    eep = cfg.get("entity_extraction_patterns")
    if eep is not None:
        if not isinstance(eep, dict):
            raise ValueError(
                "entity_extraction_patterns must be a mapping of entity_type -> regex string"
            )
        import re as _re
        patterns_to_probe: dict[str, str] = {}
        for entity_type, pattern_str in eep.items():
            if not isinstance(pattern_str, str):
                raise ValueError(
                    f"entity_extraction_patterns[{entity_type!r}] must be a string; "
                    f"got {type(pattern_str).__name__!r}"
                )
            try:
                _re.compile(pattern_str)
            except _re.error as exc:
                raise ValueError(
                    f"entity_extraction_patterns[{entity_type!r}]: invalid Python regex: {exc}\n"
                    f"  Pattern: {pattern_str!r}\n"
                    f"  Note: config-supplied patterns are compiled at ingest time and must be "
                    f"valid Python regex syntax (re module). Catastrophic-backtracking risk: "
                    f"avoid unbounded quantifiers on wide character classes in user-supplied "
                    f"patterns. See cortex/extractor.py for the default bounded patterns."
                ) from exc
            patterns_to_probe[entity_type] = pattern_str
        # SEC-GRAPH-009: ONE isolated batch probe for the whole config (never one
        # process per pattern — see _redos_probe_batch's docstring for the design).
        _redos_probe_batch(patterns_to_probe)


def is_stub_model(cfg: dict[str, Any]) -> bool:
    return str(cfg.get("model", "")).upper() == "STUB"
