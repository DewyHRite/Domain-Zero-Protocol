"""cortex_ui -- Cortex Browser UI top-level package (v9.13.0, task UI-02).

NEW top-level package at the repository root, a PEER of the CLI
(`.protocol-state/brain/brain.py`) over the same `cortex.*` domain modules
(governing spec Sec5.1: "keeps CLI and browser adapters as peers over the
same domain behavior"). It is deliberately NOT nested under the brain tree.

sys.path self-wiring (documented decision, task UI-02)
------------------------------------------------------
The `cortex` domain package lives at `.protocol-state/brain/cortex/` and is
importable only when `.protocol-state/brain` is on sys.path. The existing
consumers each wire this themselves (tests via `tests/conftest.py`, the CLI
implicitly by living in that directory). `cortex_ui` follows the same
explicit pattern: importing `cortex_ui` inserts
`<repo_root>/.protocol-state/brain` at the FRONT of sys.path, where
`<repo_root>` is derived from this file's own location (this package sits
directly under the repo root, so `parents[1]` is the root). Consequences:

- Any entry point that can `import cortex_ui` (repo root on sys.path or as
  the working directory) transitively gets `cortex.*` with no extra setup.
- The wiring is idempotent (no duplicate insertion) and front-inserted so
  the repo's own brain tree wins over any stale same-named module elsewhere
  (the same eviction concern tests/conftest.py documents).
- If the brain tree is missing, the insertion is skipped and the facade
  modules fail at import with an ordinary ImportError naming `cortex` --
  loud, not masked.

This is proven by a clean-interpreter subprocess test in
`tests/cortex_ui/test_facade_contract.py` that imports `cortex_ui` WITHOUT
any test-harness path help and then imports `cortex`.
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BRAIN_DIR = _REPO_ROOT / ".protocol-state" / "brain"

if _BRAIN_DIR.is_dir() and str(_BRAIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BRAIN_DIR))
