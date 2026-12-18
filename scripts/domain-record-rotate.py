#!/usr/bin/env python3
"""[STUB] Legacy domain-record rotation script -- REPLACED by scripts/dzp-rotate.py.

Domain Zero Protocol -- FEAT-RECORDROTATION-9.13.0-001 (train Amendment 9,
task A9.14).

This script no longer rotates anything. Under ANY arguments (including none)
it prints a pointer to the new hardened rotation engine and exits 2.

Security note (SEC-RECORDROTATION-9.13.0-020, Megumi A9.19 review): this
script previously wrote `.dzp-domain/.rotation-metadata.json` directly,
OUTSIDE the hardened rotation engine (`.protocol-state/rotation.py`) -- the
same sidecar A9.19 hardened against CWE-59 symlink redirection. While this
script remained executable it was an unhardened path to a file the engine
now guards. Converting it to a non-executing shim closes that path entirely:
it can no longer perform a rotation or write that file, under any arguments.

Access (unchanged from the legacy script's own convention): Gojo + Sukuna.

Migration:
    python scripts/dzp-rotate.py rotate domain-record [--reason ...]
    python scripts/dzp-rotate.py rotate --all
    python scripts/dzp-rotate.py check [--json]
    python scripts/dzp-rotate.py status
    python scripts/dzp-rotate.py verify [--json]

See docs/guides/RECORD_ROTATION.md for the full migration guide.
"""
from __future__ import annotations

import sys

_POINTER = """\
[domain-record-rotate] REMOVED: this script no longer rotates domain.record.md (FEAT-RECORDROTATION-9.13.0-001).

Use the hardened rotation engine instead:
  python scripts/dzp-rotate.py rotate domain-record [--reason ...]
  python scripts/dzp-rotate.py rotate --all
  python scripts/dzp-rotate.py check [--json]

See docs/guides/RECORD_ROTATION.md for the full migration guide.

(Closing SEC-RECORDROTATION-9.13.0-020: this legacy script wrote
.dzp-domain/.rotation-metadata.json outside the hardened engine -- it can no
longer write that file or perform a rotation, under any arguments.)
"""


def main() -> int:
    print(_POINTER, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
