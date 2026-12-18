"""Facade: Release domain (governing Sec10 row: go/no-go and release-check
with server-enforced trust floor).

Pure observation over recorded release evidence -- `read`. Wired directly to
the UI-01d-extracted `cortex.release.compute_go_no_go` (which carries the
SEC-GRAPH-002 trust-floor rejection internally -- the facade adds nothing on
top; the trust floor is domain logic, not adapter logic).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cortex import release as _release

from . import capability


@dataclass(frozen=True)
class GoNoGoRequest:
    store: Any  # cortex.store.Store
    release_id: str
    trust: str = "trusted,semi"


@dataclass(frozen=True)
class GoNoGoResult:
    verdict: dict


@capability("read")
def go_no_go(request: GoNoGoRequest) -> GoNoGoResult:
    """Release go/no-go verdict pack -- cortex.release.compute_go_no_go."""
    return GoNoGoResult(
        verdict=_release.compute_go_no_go(
            request.store,
            request.release_id,
            trust=request.trust,
        )
    )
