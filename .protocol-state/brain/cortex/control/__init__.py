"""Cortex control store -- the authoritative, browser-facing store for owner
identity, preference/profile authority, and metadata-only telemetry.

v9.13.0 UI-05/UI-71 (governing spec `docs/superpowers/specs/
2026-08-03-cortex-browser-control-plane-v9-12-design.md` §7.1;
SIEM broadening `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
§4). `control.db` is deliberately a SEPARATE file from `brain.db` (governing
§6.2) so login/recovery guidance works even when Cortex itself is encrypted,
corrupt, or missing -- see `store.py`'s module docstring for the risk-register
item 3 property this separation exists to guarantee, and why it is tested
directly rather than assumed.
"""

__all__ = [
    "store",
    "owner_identity",
    "keyring_capability",
    "profile",
    "mirror",
    "disclosure",
    "audit",
    "audit_chain",
    "bootstrap",
    "migrate_legacy_macos",
    "telemetry_ingest",
    "siem_serialize",
    "siem_purge",
    "siem_export",
    "notifications",
]
