"""Embedding adapter for Cortex."""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
from typing import Iterable

from .errors import DependencyError

_DEFAULT_DIM = 384

# What fastembed's HuggingFace-hub downloader needs besides the model file (it snapshots these patterns; fastembed
# 0.3.6 `download_files_from_huggingface`). `preprocessor_config.json` is requested too but not every model has one,
# so it is not required.
_REQUIRED_HF_FILES = ("config.json", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json")


def _model_description(model: str) -> "dict | None":
    """What fastembed lists for `model` (name, dim, sources, model_file, ...), case-insensitively like fastembed itself,
    or None when it does not list it, cannot be imported, or cannot enumerate its models. Never raises."""
    try:
        from fastembed import TextEmbedding

        wanted = str(model).lower()
        for entry in TextEmbedding.list_supported_models():
            if str(entry.get("model", "")).lower() == wanted:
                return dict(entry)
    except Exception:  # noqa: BLE001 - "not listed / cannot tell" is a normal answer
        return None
    return None


def _nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _hf_snapshot_complete(cache: Path, repo: str, description: dict) -> bool:
    """The revision `refs/main` names (the one an OFFLINE `snapshot_download` resolves) is a directory under
    `snapshots/` holding every required file, none empty."""
    base = cache / ("models--" + repo.replace("/", "--"))
    try:
        revision = (base / "refs" / "main").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return False
    if not revision or revision in (".", "..") or "/" in revision or "\\" in revision:
        return False  # a ref is a single path segment; never follow one out of `snapshots/`
    snapshot = base / "snapshots" / revision
    model_file = description.get("model_file")
    if not isinstance(model_file, str) or not model_file or not snapshot.is_dir():
        return False
    needed = [*_REQUIRED_HF_FILES, model_file, *[str(f) for f in description.get("additional_files", [])]]
    return all(_nonempty_file(snapshot / name) for name in needed)


def _archive_dir_complete(cache: Path, model: str, description: dict) -> bool:
    """A url-sourced model is extracted atomically to `fast-<name>/` (fastembed `retrieve_model_gcs`): complete when
    that directory holds the model file."""
    model_file = description.get("model_file")
    if not isinstance(model_file, str) or not model_file:
        return False
    return _nonempty_file(cache / f"fast-{str(model).split('/')[-1]}" / model_file)


def model_cache_status(model: str, cache_dir: "str | Path") -> str:
    """SEC-CORTEXUIPREWARMGUARD-9.13.0-P3-001 (AMD10-149): is the model's cache usable WITHOUT the network?
    "complete" -- every file fastembed would need for `model` is in `cache_dir` (a HuggingFace snapshot named by
    `refs/main`, or the extracted archive directory); "incomplete" -- fastembed lists the model but the cache lacks
    something (a partial download, a foreign cache, a missing directory); "unknown_model" -- fastembed does not list
    it (or cannot be asked), so it will refuse the build before fetching anything. Read-only; never raises."""
    description = _model_description(model)
    if description is None:
        return "unknown_model"
    try:
        cache = Path(cache_dir)
        sources = description.get("sources") or {}
        hf = sources.get("hf")
        if hf and _hf_snapshot_complete(cache, str(hf), description):
            return "complete"
        if sources.get("url") and _archive_dir_complete(cache, model, description):
            return "complete"
    except Exception:  # noqa: BLE001 - cannot prove it, so it is not complete
        return "incomplete"
    return "incomplete"


def model_cache_complete(model: str, cache_dir: "str | Path") -> bool:
    return model_cache_status(model, cache_dir) == "complete"


def resolve_model_dim(model: str, default: int = _DEFAULT_DIM) -> int:
    """The vector dimension of `model`: what fastembed lists for it, else `default`. The STUB model has no listed
    dimension (its vectors are synthetic, sized by the caller), so it is always `default`. SEC-CORTEXUISTOREDIM-9.13.0-P3-001:
    the ONE rule the Embedder and every store-only Store use, so they cannot disagree about the width."""
    if str(model).upper() == "STUB":
        return default
    description = _model_description(model)
    dim = description.get("dim") if description else None
    return dim if isinstance(dim, int) and not isinstance(dim, bool) and dim > 0 else default


class Embedder:
    """Embedding adapter.

    INVARIANT (ISS-EMBEDDERSTATELESS-9.13.0-001): an Embedder MUST stay
    stateless after ``__init__``. ``embed`` and ``embed_many`` may read the
    attributes ``__init__`` set, but must never assign to ``self`` (or build any
    per-instance cache): the Cortex UI shares ONE instance across worker threads
    (retrieval, remember and an index run embed on it concurrently, with no lock
    around the calls), and that is safe only because nothing on the instance
    changes per call. Add per-call state as locals, or give the instance its own
    lock first. A dev-repo test pins this.
    """

    def __init__(
        self,
        model: str,
        *,
        cache_dir: str | Path | None = None,
        stub: bool = False,
        dim: "int | None" = None,
        threads: int | None = None,
        embed_batch_size: int | None = None,
    ):
        self.model = model
        self.stub = stub or model.upper() == "STUB"
        # SEC-CORTEXUISTOREDIM-9.13.0-P3-001 (AMD10-149): an explicit `dim` wins; otherwise the MODEL's dimension
        # (a stub model keeps the historic 384), so this Embedder and a store-only Store built for the same config
        # agree about the width of the vector table.
        self.dim = dim if dim is not None else (_DEFAULT_DIM if self.stub else resolve_model_dim(model, _DEFAULT_DIM))
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self._model = None
        # AMD10-82 (ISS-CORTEXINDEXMEM-9.13.0-001): forwarded to fastembed's
        # own `TextEmbedding.embed(..., batch_size=...)` in embed_many()
        # below, overriding fastembed's internal default of 256
        # documents/ONNX-run. `None` means "omit the kwarg entirely, let
        # fastembed pick its own default" -- same contract as `threads`
        # above (AMD10-74 Part B).
        self.embed_batch_size = embed_batch_size
        # AMD10-122 (ISS-INDEXADMISSION-9.13.0-001): the intra-op thread cap this
        # session was BUILT with (None = the runtime default, i.e. uncapped).
        # onnxruntime fixes it at session creation, so it is a fact about the
        # instance, set once here like every other attribute (ISS-EMBEDDERSTATELESS
        # holds: embed/embed_many never assign it). The index admission tripwire
        # (`cortex.index_admission.require_grant`) refuses to run an index on a
        # session whose cap differs from the granted cap.
        self.threads = threads

        if not self.stub:
            # BUG-CORTEX-003 (v9.3.0): Windows without Developer Mode/admin cannot
            # create symlinks, so huggingface_hub prints a noisy UserWarning about
            # degraded caching on the first real index. Suppress the warning by
            # default (setdefault keeps any explicit user override). BUG-CORTEX-004:
            # silence the telemetry/Xet HTTP-fallback notice the same way. These are
            # set just before fastembed (which imports huggingface_hub) is loaded.
            os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            try:
                from fastembed import TextEmbedding
            except Exception as exc:  # pragma: no cover - depends on optional package
                raise DependencyError("fastembed is not installed; use model: STUB for tests or install requirements-brain.txt") from exc
            kwargs = {"model_name": model}
            if self.cache_dir:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                kwargs["cache_dir"] = str(self.cache_dir)
                # SEC-CORTEXUIPREWARMGUARD-9.13.0-P3-001 / SEC-SHAREDEMBEDDER-9.13.0-P3-004 (AMD10-149): a cache that
                # PROVES complete is built from disk only. Without `local_files_only` fastembed's downloader asks the
                # Hub for the latest revision even when every file is already cached (an unasked network call, at
                # launch, before authentication, for the startup prewarm). An incomplete cache, or a model fastembed
                # does not list, builds exactly as before, so a first-run download still works at the first real use.
                if model_cache_complete(model, self.cache_dir):
                    kwargs["local_files_only"] = True
            # AMD10-74 Part B (ISS-CORTEXINDEXNOTHROTTLE-9.13.0-001): only
            # forwarded when explicitly given -- omitting the kwarg entirely
            # (rather than passing threads=None) lets fastembed/onnxruntime
            # pick its own internal default for every non-index command
            # (query/remember), which never construct an Embedder with a cap.
            if threads is not None:
                kwargs["threads"] = threads
            self._model = TextEmbedding(**kwargs)

    def embed(self, text: str) -> list[float]:
        if self.stub:
            return _stub_vector(text, self.dim)
        assert self._model is not None
        vector = next(iter(self._model.embed([text])))
        return [float(x) for x in vector]

    def embed_many(self, texts: Iterable[str]) -> list[list[float]]:
        items = list(texts)
        if self.stub:
            return [self.embed(text) for text in items]
        assert self._model is not None
        # AMD10-82: omit the kwarg entirely when unset (None) rather than
        # passing batch_size=None -- fastembed's own default (256) applies
        # only in that omitted case, matching the `threads` kwarg contract.
        kwargs: dict = {}
        if self.embed_batch_size is not None:
            kwargs["batch_size"] = self.embed_batch_size
        return [[float(x) for x in vector] for vector in self._model.embed(items, **kwargs)]


def _stub_vector(text: str, dim: int) -> list[float]:
    seed = hashlib.sha256(text.encode("utf-8")).digest()
    values: list[float] = []
    counter = 0
    while len(values) < dim:
        block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
        values.extend(((byte / 255.0) * 2.0) - 1.0 for byte in block)
        counter += 1
    vector = values[:dim]
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]
