"""Facade: Legal domain (governing Sec10 row: disclosure text/version,
accept, revoke, receipt history, and release claim register).

TYPED STUBS THROUGHOUT: the disclosure-receipts backend is Phase-2
scaffolding (`cortex/control/disclosure.py`, UI-10 -- unpopulated in
v9.13.0, since no persona ships to generate a receipt; plan Sec0.1
boundary), and the read/accept/revoke surfaces build on it in later phases.
Capability classes declared now: disclosure text/receipts/claim register
are `read`; accept/revoke durably record consent state -- `mutate`.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import capability, stub_error

_PHASE = "Phase 2 scaffolding (UI-10) + later-phase surfaces (plan Sec2)"


@dataclass(frozen=True)
class DisclosureRequest:
    pass


@dataclass(frozen=True)
class DisclosureResult:
    text: str
    version: str


@capability("read", wired=False)
def get_disclosure(request: DisclosureRequest) -> DisclosureResult:
    raise stub_error("legal.get_disclosure", _PHASE)


@dataclass(frozen=True)
class AcceptDisclosureRequest:
    version: str


@dataclass(frozen=True)
class ReceiptResult:
    receipt: dict


@capability("mutate", wired=False)
def accept_disclosure(request: AcceptDisclosureRequest) -> ReceiptResult:
    raise stub_error("legal.accept_disclosure", _PHASE)


@dataclass(frozen=True)
class RevokeDisclosureRequest:
    version: str


@capability("mutate", wired=False)
def revoke_disclosure(request: RevokeDisclosureRequest) -> ReceiptResult:
    raise stub_error("legal.revoke_disclosure", _PHASE)


@dataclass(frozen=True)
class ReceiptHistoryRequest:
    pass


@dataclass(frozen=True)
class ReceiptHistoryResult:
    receipts: list[dict]


@capability("read", wired=False)
def get_receipt_history(request: ReceiptHistoryRequest) -> ReceiptHistoryResult:
    raise stub_error("legal.get_receipt_history", _PHASE)


@dataclass(frozen=True)
class ClaimRegisterRequest:
    pass


@dataclass(frozen=True)
class ClaimRegisterResult:
    claims: list[dict]


@capability("read", wired=False)
def get_release_claim_register(request: ClaimRegisterRequest) -> ClaimRegisterResult:
    raise stub_error("legal.get_release_claim_register", _PHASE)
