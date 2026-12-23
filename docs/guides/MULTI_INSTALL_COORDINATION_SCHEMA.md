<!-- [CORE FILE] - Domain Zero Protocol v9.13.1 -->
# Multi-Install Coordination — Per-Project Opt-In Schema

**Version**: 1.0.0
**Last Updated**: 2026-09-22
**Status**: Schema documentation only — no code reads or validates this settings file yet
**Audience**: DZP operators running more than one Domain Zero install on the same machine
**Feature ID**: `FEAT-MULTIINSTALL-9.13.0-003` (train row AMD10-78)

> **One-line mental model**: this document describes the *shape* of a setting that intentionally
> does not live in this repository's tracked `protocol.config.yaml` — it lives in a local,
> gitignored file only the USER creates, on the USER's own machine.

---

## 1. Why this exists

When several Domain Zero installs run on one physical machine at once (one project per install),
they may **opt in** to sharing a single machine-wide heavy-run queue via a head-coordinator
install, so heavy test/build/index runs across installs take turns instead of colliding. This
sits **on top of**, and never replaces, each install's own independent single-machine preflight
(`safety.resource_gate` in `protocol.config.yaml`, enforced by `scripts/resource_gate.py`).

Full design and rationale: `docs/superpowers/specs/2026-09-22-multi-install-coordination-design.md`
(USER-approved 2026-09-22, `ISS-MULTIINSTALLCOORD-9.13.0-001`), section 3, "Per-project opt-in".
Operational behavior — the handshake, message shapes, coordinator role, fallback posture — is
documented separately in `protocol/skills/gojo/roe-and-tiers.md`, "MULTI-INSTALL COORDINATION"
(Part D). This document covers **only** the configuration schema; it does not restate the
operational text and does not build any of it.

Opt-in is **per project** and **default OFF**, with no exceptions assumed — identical to every
other cross-project trust decision this protocol makes (see `roe-and-tiers.md`'s existing
Sensitive-project carve-out for cross-project session messaging generally).

---

## 2. Why the setting is never stored in `protocol.config.yaml`

`protocol.config.yaml` is committed to git and, for a released install, shipped verbatim to every
consumer. A per-project opt-in choice — "this project may message peer installs about heavy runs,
and/or this install is the machine's head coordinator" — is **local machine state**, not a
protocol default. Storing it in the tracked file would either:

- ship coordination **on by default** to every consumer the moment a maintainer's own local choice
  got committed by habit (never intended — default is OFF, no exceptions), or
- **leak** this project's own opt-in choice and human-chosen label into git history the instant a
  USER turns it on.

Both are exactly the failure mode the design's "local, gitignored, never-committed, never-shipped"
storage rule exists to prevent. `protocol.config.yaml` therefore carries a **comment-only** block
(see its "MULTI-INSTALL COORDINATION" section, immediately after `safety.resource_gate`)
documenting this same schema — nothing in that file is live, parsed YAML for this feature.

---

## 3. Where the real setting lives

A local, gitignored file: **`.dzp-coordination/coordination.local.yaml`**.

- The whole `.dzp-coordination/` directory is gitignored (see `.gitignore`'s own "MULTI-INSTALL
  COORDINATION" entry, added in the same row as this document) — protected **before** the file
  exists, the same way `.dzp-domain/archive/` is protected before any archive has been written.
- This storage model was chosen over the alternative `protocol.config.local.yaml` name already
  present in `.gitignore` under "Local configuration overrides (if implemented)": nothing in this
  repository reads that file, so it is an aspirational name, not a working mechanism. The
  `.dzp-domain/`-style pattern was verified working (`git check-ignore -v
  .dzp-domain/domain.record.md .dzp-domain/archive/` → both correctly ignored) before it was
  reused here, per the standing instruction to reuse a verified mechanism rather than invent a
  new one.
- **Nobody creates this file automatically.** A USER who wants to opt a project in creates it by
  hand, once, locally.
- **No code in this repository reads, validates, or requires this file as of this row.** That is
  deliberate — this row is schema documentation only. A reader of this file, or a coordinator runtime,
  is separate, not-yet-built future work (design spec section 10, row G). Two related rows have
  landed without changing that: row C (`gojo.agent.md`'s head-coordinator section, AMD10-77) is
  Gojo-facing behavioral prose, and row E (`scripts/heavy_run_message.py`, AMD10-79) validates
  heavy-run *messages*, not this settings file — see section 5 below.

---

## 4. Proposed shape

Exactly as given in the design spec, section 3:

```yaml
cross_project_coordination:
  enabled: false     # default; USER sets true, once, per project
  role: peer         # "peer" | "coordinator"
  label: "<short, non-path, non-identifying label>"
```

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | boolean | `false` | Whether this project's install participates in multi-install coordination at all. |
| `role` | string enum: `peer` \| `coordinator` | `peer` | `coordinator` is a special case of opt-in: exactly one project on the machine may hold it at a time, and it is a manual, USER-set, one-at-a-time assignment — never elected or inferred (design spec section 1 and section 4). |
| `label` | string | none | A short, non-path, non-identifying label used when messaging peer installs — never a full filesystem path, project name, or anything that could identify the USER or the machine (see `roe-and-tiers.md`'s "Minimum-necessary content only" rule). |

None of these keys are validated, defaulted, or read by any script in this repository as of this
row. This table documents the **proposed** shape for when a reader is eventually built, not a
contract any code currently honors.

---

## 5. Relationship to other rows

| Row | What it covers |
|---|---|
| B | ROE Part D operational text (`roe-and-tiers.md`) |
| C | `gojo.agent.md` head-coordinator behavior |
| D (this row, AMD10-78) | This schema document + `protocol.config.yaml` comment block + `.gitignore` entry |
| E | Harness-agnostic message-shape validator |
| F | Upgrade-path guide for older/non-DZP peers (a separate document from this one) |
| G | Mechanized queue/grant-tracking tool (USER-decided open question; not committed to yet) |

**For the current shipped/not-yet-shipped status of each row**, see
`protocol/skills/gojo/roe-and-tiers.md`'s "What Part D does not yet ship" section — the single
canonical list. This document does not keep its own copy of that status, because a per-document copy
is exactly what went stale here: an earlier version of this table called row C "Undispatched" after it
had already landed in AMD10-77 (`SEC-ROEDOC-9.13.0-P1-003`).

This document will need a follow-up edit once code that reads or validates this settings file
exists (for example row G) — at that point the "no code reads this" statements above become stale
and must be corrected, not left as-is. (Rows C and E have already landed but do not trigger this:
row C is behavioral prose in `gojo.agent.md`, and row E's `scripts/heavy_run_message.py` validates
heavy-run messages, not this file; see the note in section 3 above.)
