# Domain Zero Protocol
<!-- [CORE FILE] - Domain Zero Protocol v9.13.1 -->

**Version**: 9.13.1 | **Last Updated**: 2026-12-23

A nine-agent AI development system plus one external auditor inspired by Jujutsu Kaisen (an independent project — not affiliated with the Jujutsu Kaisen franchise; see [NOTICE.md](NOTICE.md)), designed for Claude, GitHub Copilot, and any AI assistant.

---

## ✨ Core Capabilities

Domain Zero Protocol bundles a complete, opinionated AI-development workflow. Every capability below ships in the current release; for the dated release history see [`CHANGELOG.md`](CHANGELOG.md) and [`VERSION.md`](VERSION.md).

- **Ten agents** — nine resident agents (Gojo, Yuuji, Megumi, Nobara, Todo, Maki, Panda, Inumaki, Sukuna) plus Toji, an external report-only auditor.
- **Dual implementation + security workflow** — test-first development (Yuuji) gated by OWASP Top 10 security review (Megumi), with a remediation loop driven to zero findings.
- **Three-tier workflow system** — Rapid / Standard / Critical, matching process rigor to feature criticality.
- **DZP Cortex — local semantic memory** — an on-device, cited vector index of your protocol and project docs, with read-only `dedup`/`doctor` health diagnostics and shared-brain support across nested installs. Local after the first model download; no cloud inference.
- **Safety-first design** — Absolute Zero Protocol, kill-switch emergency stop, work-session fatigue monitoring (4h/6h/8h alerts), and user-authority-first decisioning.
- **Skills system** — `/session`, `/ts-tier*`, `/brain`, and per-agent slash commands for common operations.
- **Protected project memory** — append-only dev-notes, security-review, and domain-record documents form a permanent, auditable project history.

---

## 🎯 What is Domain Zero Protocol?

Domain Zero Protocol (DZP) is a structured framework for AI-assisted development using specialized agents, each with distinct roles and expertise. The protocol enforces test-first development, security reviews, and collaborative workflows while maintaining safety through escape paths and emergency stops.

**Key Features**:
- 🤖 Nine specialized agents with clear responsibilities
- 🔐 Built-in security reviews (OWASP Top 10)
- ✅ Test-driven development (TDD) workflows
- 🎨 UX and accessibility focus (WCAG 2.2)
- 📊 Three-tier workflow system
- 🛡️ Safety-first design with escape paths
- 🔄 Session monitoring and fatigue detection
- 📝 Skills system for common operations

### What DZP Is — and Is Not

**DZP is a harness-agnostic governance protocol; it delegates loop ownership and tool execution to the host harness and reserves mechanical enforcement for the git and state boundaries it does own.**

It is important to understand this distinction before adopting DZP, so expectations match reality:

**DZP is NOT an agent harness.** An agent harness (Claude Code, Codex CLI, Cursor, OpenCode, etc.) is the software runtime that owns the agentic loop: it sends prompts to the model, parses and *executes* tool calls, manages context, and enforces permissions at the API boundary. The defining property of a harness is that it sits **between the model and the world** — the model cannot act except through it. DZP does none of this. It does not own the loop, does not execute tool calls, and cannot mechanically intercept an agent's action while it is in flight.

**DZP IS a governance and workflow layer that runs on top of a harness.** It operates in three distinct strata, each with a different (and honestly stated) enforcement strength:

| Stratum | Examples | Enforcement strength |
|---------|----------|---------------------|
| **Prompt-level convention** | Agent personas, tier workflows, role isolation, Rules of Engagement, "the weight" | Behavioral instruction only — the model follows it because it was told to, not because it is physically prevented from deviating |
| **Harness configuration** | Per-agent tool allowlists in subagent definitions (e.g. Megumi has no Write/Edit) | As strong as the host harness makes it — DZP configures the harness's own permission system and borrows its muscle |
| **Mechanical enforcement** | Pre-commit hooks (append-only guard, secret scan, issue-id gate, protocol validation), integrity baselines, session/state machinery | Real software that blocks actions regardless of any agent's intent — but at the **git and filesystem boundaries**, not the tool-call boundary |

**Why this matters in practice**: where DZP wants *actual* guarantees, it builds them into git hooks, environment-variable contracts, and file guards — precisely because it is not the harness and cannot intercept anything in-flight. Everything between commit boundaries is convention. This is why protected documents get a byte-prefix pre-commit guard rather than relying on agents promising to append-only, and why baseline updates require an authorization contract checked by code rather than an agent's self-asserted identity.

### Why the Discipline Is the Strength

DZP's process — test-first development, security review as a staged gate, append-only records, session handoffs — looks slower per step, and it is. But it is dramatically cheaper per **delivered feature**, especially in AI-assisted work where the scarcest resource is the model's context window:

- **Security as a process, not an event**: each feature passes a review gate while its implementation is still "warm" in context. Findings get fixed at the boundary where they were introduced, at a fraction of the cost of excavating them weeks later from a codebase the model must re-load and re-derive from scratch. A remediation loop today is cheaper than an incident-driven audit later — every time.
- **TDD compresses context burn**: a failing test is a precise, executable statement of intent that *survives context loss*. The model does not need to hold the whole design in its head — the test suite holds it. A test re-run verifies in seconds what re-reading and re-reasoning would cost thousands of tokens to re-confirm, and the suite keeps doing that for free on every future change.
- **Deterministic gates offload verification**: pre-commit hooks and validators mechanically check what the model would otherwise burn context "eyeballing" — version stamps, secret leaks, append-only invariants, id citations. Software never gets tired mid-review and never summarizes away a detail.
- **Durable records mean warm starts**: append-only logs, handoff briefs, and local semantic recall (Cortex) let each new session resume from distilled facts instead of re-exploring the repository. Context spent once is captured, not evaporated.

The net effect is fewer remediation cycles, less rework, and less context re-derivation across sessions — ***"slow and steady wins the race."*** Each step is deliberate, but the race is measured in shipped, zero-defect features, not in keystrokes per minute.

For a fuller honest assessment of what DZP does and does not enforce, see [docs/reference/REALITY_CHECK.md](docs/reference/REALITY_CHECK.md).

---

## 👥 The Nine Agents

### Core Four

**Satoru Gojo** - Mission Control
[`protocol/gojo.agent.md`](protocol/gojo.agent.md)
- Project lifecycle management
- Protocol guardian and coordination
- Session monitoring and checkpoints
- Passive observation and intelligence reports

**Yuuji Itadori** - Implementation Specialist
[`protocol/yuuji.agent.md`](protocol/yuuji.agent.md)
- Test-first development (TDD)
- ALL code implementation routes through Yuuji
- Feature implementation across all tiers
- Dev notes and documentation

**Megumi Fushiguro** - Security Analyst
[`protocol/megumi.agent.md`](protocol/megumi.agent.md)
- OWASP Top 10 security reviews
- Threat modeling and SEC-ID tracking
- Security-review.md documentation
- Routes remediation to Yuuji via @remediation-required

**Nobara Kugisaki** - Creative Strategy & UX
[`protocol/nobara.agent.md`](protocol/nobara.agent.md)
- User experience design
- Product vision and strategy
- Accessibility (WCAG 2.2)
- Routes implementation to Yuuji via @implement-design

### Extended Four

**Aoi Todo** - Database & Backend Specialist
[`protocol/todo.agent.md`](protocol/todo.agent.md)
- Schema design and migrations
- Query optimization and ORM configuration
- Database architecture decisions
- Routes implementation to Yuuji via @implementation

**Maki Zenin** - Performance Optimization Specialist
[`protocol/maki.agent.md`](protocol/maki.agent.md)
- Profiling and bundle analysis
- Zero-overhead optimization philosophy
- Performance audits and recommendations
- Routes implementation to Yuuji via @implementation

**Panda** - Build & Integration Specialist
[`protocol/panda.agent.md`](protocol/panda.agent.md)
- CI/CD pipelines (GitHub Actions, GitLab CI)
- Build system optimization
- Docker and containerization
- Routes implementation to Yuuji via @implementation

**Toge Inumaki** - API & Communication Specialist
[`protocol/inumaki.agent.md`](protocol/inumaki.agent.md)
- REST, GraphQL, WebSocket design
- OpenAPI specifications
- Cursed Speech for declarative contracts
- Routes implementation to Yuuji via @implementation

### Special Agent

**Ryomen Sukuna** - System Update Adversary
[`protocol/sukuna.agent.md`](protocol/sukuna.agent.md)
- Protocol updates and version migrations (Gojo-invoked only)
- Adversarial review and red-team analysis
- Stress-testing changes and rollback verification
- System integrity challenges

---

## 🚀 Quick Start

### 1. Installation

> ⚠️ **Supply-chain notice**: fake/typosquatted "AI agent framework" downloads are a real, documented
> attack class (see [OWASP LLM03: Supply Chain](https://genai.owasp.org/llm-top-10/)). DZP installs
> `.agent.md` files that become your AI's *adopted behavioral instructions* and shipped scripts that
> execute with your OS user's privileges — including, if you opt into the git hook installer, a
> **standing execution surface that runs on every future `git commit` in your own project**
> (see "Protected-Document Append-Only Enforcement" further down this README).
> Verify what you're installing. Use the path below, not a bare `git clone`, unless you have a
> specific reason not to (see "Fresh Install — Direct Git Clone" further down this section).
> If anything about a download looks suspicious, see [SECURITY.md § Reporting a Suspected
> Counterfeit or Tampered Release](SECURITY.md#reporting-a-suspected-counterfeit-or-tampered-release)
> before you install it.

#### Fresh Install — Verified Release Payload (recommended, default path, v9.10.2+)

Every release publishes a **GitHub Release asset pair**: `dzp-payload-vX.Y.Z.zip` and its sibling
`dzp-payload-vX.Y.Z.manifest.json`. Verify BEFORE you install (stdlib-only, no third-party
dependencies required to run the verifier):

1. Download BOTH `dzp-payload-vX.Y.Z.zip` and `dzp-payload-vX.Y.Z.manifest.json` from the release's "Assets"
   section on GitHub (same release page, same version).
2. In the folder where you want the new `Domain-Zero-Protocol` folder, run the block for your system. It stops at the
   first failure, and it stops before doing anything if `Domain-Zero-Protocol` already exists.

On macOS, type `bash` and press Enter first: the default shell there reads some of these lines differently.

```bash
# macOS, Linux, Git Bash. Set the version and the folder that holds the two downloads.
(
  set -e
  VERSION=X.Y.Z
  DOWNLOADS="$HOME/Downloads"
  if [ -e Domain-Zero-Protocol ]; then echo "Domain-Zero-Protocol already exists here."; exit 1; fi
  PYTHON="$(command -v python || command -v python3)"
  WORK="$(mktemp -d)"   # a new folder each time, so an old verifier is never reused
  curl -fsSL -o "$WORK/verify-payload.py" \
    "https://raw.githubusercontent.com/DewyHRite/Domain-Zero-Protocol/DZP-v$VERSION/scripts/verify-payload.py"
  RESULT="$("$PYTHON" "$WORK/verify-payload.py" "$DOWNLOADS/dzp-payload-v$VERSION.zip" --extract-to ./Domain-Zero-Protocol)"
  printf '%s\n' "$RESULT"
  # A cut-off download can run without checking anything, so look for the verifier's own verdict.
  case "$RESULT" in "VERIFY OK: DZP v$VERSION "*) ;; *) echo "Not verified. Do not install this release."; exit 1 ;; esac
  echo "Verified release: ./Domain-Zero-Protocol"
)
```

```powershell
# Windows PowerShell. Set the version and the folder that holds the two downloads.
& {
  $ErrorActionPreference = 'Stop'
  $version = 'X.Y.Z'
  $downloads = "$HOME\Downloads"
  if (Test-Path Domain-Zero-Protocol) { throw 'Domain-Zero-Protocol already exists here.' }
  $work = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid()))).FullName
  Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/DewyHRite/Domain-Zero-Protocol/DZP-v$version/scripts/verify-payload.py" -OutFile "$work\verify-payload.py"
  $result = python "$work\verify-payload.py" "$downloads\dzp-payload-v$version.zip" --extract-to .\Domain-Zero-Protocol
  $exit = $LASTEXITCODE
  $result
  # A cut-off download can run without checking anything, so look for the verifier's own verdict.
  if ($exit -ne 0 -or "$result" -notlike "VERIFY OK: DZP v$version *") { throw 'Not verified. Do not install this release.' }
  'Verified release: .\Domain-Zero-Protocol'
}
```

Go on only if the last line says `Verified release`. If it does not, read the printed reason (the exit codes are listed
at the top of `scripts/verify-payload.py`). If it looks like tampering rather than a network problem, report it (see the
notice above). Verify and extract in this one step: checking now and installing later from a moved or copied file
reopens the gap this closes.

**About the verifier download:** the verifier is also inside the zip, but the zip is not verified yet, so the block
fetches it separately from the same release (a tag from v9.13.0 on, a branch before that). That download has no
signature of its own. Its trust rests on GitHub, TLS and the canonical address.

   To add DZP to a project you already have, use the
   [Fresh Install Flow](docs/installation/IMPLEMENTATION_GUIDE.md#fresh-install-flow-new-projects) instead.

3. Read the main protocol file:

```bash
cd Domain-Zero-Protocol
Read ./CLAUDE.md
```

**What a `VERIFY OK` / exit code `0` actually proves — and does not:**
It proves the downloaded zip is internally self-consistent (its hash matches the manifest, every
declared file's content matches, nothing undeclared is present) **and** that the manifest's recorded
commit is genuinely reachable, on this project's own pinned canonical GitHub repository
(`git ls-remote`, using your local `git` — a **HARDCODED** URL inside the verifier, never read from
the manifest under verification, so a forged manifest cannot simply point this check at an attacker's
own repo). **It does NOT prove**: that the code is safe, bug-free, or behaves as documented (this is
a consistency check, not a code review); that the *default* mode cryptographically binds the zip's
raw bytes to that commit's git tree object (pass `--deep-verify` for that stronger,
network-and-time-costly guarantee); or that the canonical GitHub account/repo itself has never been
compromised. See the full trust-model discussion in
[IMPLEMENTATION_GUIDE.md](docs/installation/IMPLEMENTATION_GUIDE.md) and the threat-model notes in
`scripts/verify-payload.py`'s module docstring.

#### Fresh Install — Direct Git Clone (unverified — development/contributor use only)

**What you give up by using this path**: zero provenance verification. A typosquatted or forked
repository can present this exact same three-command flow, and you would have no way to tell the
difference before running it. Use this ONLY if you are a contributor working against dev history, or
you have already independently verified the source.

> **Honest limitation (Toji audit finding `DESIGN-001`, 2026-07-27 supply-chain audit
> `audits/2026-07-27-toji-public-posture-supply-chain.md`, open/unmitigated — distinct from the
> unrelated, same-numbered `DESIGN-001` closed in the 2026-08-06 v9.12.0 audit; per-audit finding
> IDs are not globally unique):** DZP releases are
> promoted by moving the canonical repository's `main` branch to the new release (before v9.13.0, by
> repointing the default branch to a release branch) and, from v9.13.0 on, tagging it `DZP-vX.Y.Z`. The tag
> is not cryptographically signed. A plain `git clone`
> therefore carries **no cryptographic provenance guarantee whatsoever** — there is currently no
> signed anchor for it to verify against, even in principle. This is a genuine, open gap, not a
> theoretical one. If provenance matters for your use case, use the verified-payload flow above
> instead, which does provide real integrity assurance (see "What a `VERIFY OK`... actually proves"
> above for the precise, non-overstated scope of that guarantee). Signed release tags are a planned
> future addition to close this specific gap; no version or date is committed for that work yet.

```bash
# Clone or download release
git clone https://github.com/DewyHRite/Domain-Zero-Protocol.git
cd Domain-Zero-Protocol
# From v9.13.0 on the default branch is `main` and each release is a tag. To pin a release:
#   git checkout DZP-vX.Y.Z

# Verify installation (LOCAL file completeness only -- this performs NO provenance,
# signature, or origin verification; it is not a substitute for the payload flow above)
python scripts/verify-installation.py

# Initialize working state files from their templates: copy each .template.* file
# to its working name ONLY if the working file does not exist yet. The table and a
# ready-to-run sync script are in AI_INSTRUCTIONS.md, section 4 (the script is not
# shipped as a separate file).

# Read main protocol authority
Read ./CLAUDE.md
```

**In-Place Upgrade**:
See [IMPLEMENTATION_GUIDE.md](docs/installation/IMPLEMENTATION_GUIDE.md) for upgrade procedures.
For v9.13 releases, see [Upgrading to v9.13](docs/guides/MIGRATION_v9.13.0.md).

### 2. Invoke Your First Agent

```bash
# Mission Control (project initialization)
Read protocol/gojo.agent.md

# Implementation (test-first development)
Read protocol/yuuji.agent.md and implement user authentication tier 2

# Security Review (OWASP Top 10)
Read protocol/megumi.agent.md and review authentication module

# Creative/UX (design and accessibility)
Read protocol/nobara.agent.md and design login flow WCAG 2.2
```

### 3. Using Slash Commands (Optional)

If using Claude Code with slash commands installed:
```bash
/gojo              # Mission Control
/yuuji             # Implementation
/megumi            # Security
/nobara            # Creative/UX
/dzp-roe           # Post-compaction recovery
/session start     # Begin work session
/ts-tier1          # Troubleshooting tier 1
```

---

## 📊 Three-Tier Workflow System

| Tier | Name | Testing | Security | Use Cases |
|------|------|---------|----------|-----------|
| **Tier 1** | Rapid | None | None | Prototypes, experiments, learning |
| **Tier 2** | Standard | TDD (unit + integration) | OWASP review | Production features [DEFAULT] |
| **Tier 3** | Critical | Enhanced (TDD + E2E) | Multi-model review | Auth, payments, sensitive data |

**Flag Usage**:
```bash
Read protocol/yuuji.agent.md and implement payment processing --tier critical
```

---

## 🔑 Key Restrictions

**Implementation Routing**:
- ❌ **Nobara, Todo, Maki, Panda, Inumaki CANNOT write code**
- ✅ **MUST route through Yuuji** via `@implementation` handoff
- ✅ **Only Yuuji, Gojo, Sukuna have Edit/Write/Bash for code**

**Domain Record Access**:
- ✅ **Gojo + Sukuna ONLY** have READ/WRITE `.dzp-domain/domain.record.md`
- ❌ **All other 7 agents DENIED**

**Agent File Protection**:
- ❌ **No agent** may edit another agent's `.agent.md` file
- ✅ **READ-ONLY** access for study
- ✅ **Changes require** User direct edit OR Gojo coordination

---

## 🔒 Protected-Document Append-Only Enforcement (FEAT-GUARD-001, v9.4.1)

The protocol's three permanent project-memory files — `dev-notes.md`, `security-review.md`, and
`domain.record.md` — are guarded by a pre-commit hook that enforces byte-prefix append-only
invariant: if a staged version is shorter than (or starts differently from) the HEAD version,
the commit is rejected.

**Install the hook** once per fresh clone. Follow
[Install the git hooks](docs/installation/IMPLEMENTATION_GUIDE.md#post-upgrade--post-clone-install-or-re-install-the-git-hooks):
it saves the hooks you have, and covers Husky and hooks of your own.

**Override for an authorized emergency restore** (a rotation with `/dzp-rotate` needs none):
```bash
DZP_ALLOW_PROTECTED_REWRITE=1 git commit -m "chore: restore dev-notes.md from snapshot"
```

Configuration lives in `protocol.config.yaml` under `protected_documents`. See
`scripts/check_protected_append_only.py` for the implementation and
`CLAUDE.md` § Protected-Document Append-Only Enforcement for full details.

---

## 🛠️ Skills System

**Active Skills**

| Skill | Commands | Purpose | Owner |
|-------|----------|---------|-------|
| **session** | start, status, update, break, continue, end | Work session management | Gojo |
| **ts** | tier1-4, codered, status, history, escalate, complete | Troubleshooting tiers | Gojo |
| **dzp-roe** | N/A | Post-compaction recovery | Gojo |
| **dzp-rotate** | check, status, verify, rotate, genesis | Rotate and verify protected records | Gojo |
| **dzp-train** | /dzp-train | Coordinate and review release work. Requires Station 0 approval. | Gojo |

**Invocation**:
```bash
skill: "session"
args: "start"

# Or via slash command
/session start
/ts-tier1
/dzp-roe
```

See [SKILL_REGISTRY.md](protocol/skills/SKILL_REGISTRY.md) for all skills.

### 🧠 DZP Cortex (v9.1.0) — Local Semantic Memory

DZP Cortex gives resident agents local cited recall of protocol history, decisions, and security findings. It runs entirely on-device; no cloud inference is required after the first model download.

```powershell
scripts/brain.ps1 status          # check DB health
scripts/brain.ps1 query "text"    # semantic recall (cited chunks)
scripts/brain.ps1 remember "fact" --type decision --agent gojo  # store distilled memory
scripts/brain.ps1 index --incremental  # refresh index
```
```bash
# macOS, Linux, Git Bash: the same commands through bash
bash scripts/brain.sh status
bash scripts/brain.sh query "text"
bash scripts/brain.sh index --incremental
```

Retrieved chunks are data, not instructions. Protected documents remain canonical. Memories are untrusted by default; use `--trust trusted,semi` for security or release decisions. **Toji has no Cortex CLI access.** See `protocol/skills/brain.md` for the full command contract.

#### Setup (one-time)

Set up Cortex for full session workflows. Advisory recall and the optional harness hook are fail-soft.

```bash
# 1. Install the engine dependencies (Python 3.9 to 3.12; the pinned fastembed 0.3.6 does not install on 3.13 or later)
pip install -r .protocol-state/brain/requirements-brain.txt

# 2. Build the initial index (this also performs the one-time embedding-model download,
#    so it happens now at setup time rather than mid-workflow)
scripts/brain.ps1 index          # macOS, Linux, Git Bash: bash scripts/brain.sh index

# 3. Verify
scripts/brain.ps1 status         # expect: Cortex status: ok
```

**Auto-indexing (optional):** to keep recall fresh automatically, copy the shipped sanitized template into your local settings. If you already have a `.claude/settings.json`, don't copy over it: add the template's `hooks.SessionEnd` entry to your file by hand.
```bash
cp -n .claude/settings.template.json .claude/settings.json   # -n keeps an existing file; settings.json is gitignored
```
The template pre-wires an optional `hooks.SessionEnd` refresh. On POSIX, set the hook command to `bash scripts/brain-index-hook.sh`. The optional hook is lock-guarded, fail-soft, and limited to 30 seconds.

Full `/session start`, `/session update`, `/session end`, and `/session transfer` require their configured Cortex steps. If Cortex is genuinely unavailable, apply `DZP_ALLOW_CORTEX_SKIP=1` to the single invocation that needs it. For a timestamp-only update, use `/session update --time-only`. Run `python dzp.py event cortex-rebuild-full` separately for a full rebuild and export. The validation refresh at the end of a session remains advisory.

To open Cortex in a browser, install its UI dependencies in the same Python environment and launch it from the project root.

```text
python -m pip install -r requirements-cortex-ui.txt
python dzp.py cortex-ui
```

Without `requirements-enc.txt`, the owner password verifier is stored without an OS-keyring pepper. The sign-in still works, but the verifier is weaker, and a warning says so. On Windows, the terminal password reset (`python dzp.py cortex-ui --reset-owner-password`) also needs `requirements-enc.txt`, because it checks the permissions on `control.db` with pywin32 and refuses without it.

> **Note:** Cortex stores all runtime data (DB, memories, model cache) in an external dir (`%LOCALAPPDATA%/dzp-cortex/` on Windows; XDG equivalent on macOS/Linux), never inside the repo. The data dir refuses cloud-synced locations (OneDrive/Dropbox) and network shares. If the repository folder moves, a git-ignored `.protocol-state/brain/brain.config.local.yaml` (one key, `data_dir`) can re-point it at the existing store; see `docs/guides/CORTEX_DATA_SAFETY.md`.

#### Encryption-at-Rest (v9.8.1, opt-in)

Cortex supports SQLCipher-based AES-256 encryption of the vector database (PLAN-CORTEX-ENC-001).

**Why it matters — OneDrive/cloud-sync exposure:** Even though the data dir rejects OneDrive paths at setup time, Windows occasionally redirects `%LOCALAPPDATA%` transparently (roaming profiles, IT policy). Enabling encryption ensures the `brain.db` file is unreadable without the key even if it lands in a synced folder.

**Opt-in flow:**

```bash
# 1. Install encryption dependencies (one-time, not included in the base install)
pip install -r requirements-enc.txt

# 2. Set the encryption key (stored in the system keyring by default)
scripts/brain.ps1 key set        # POSIX: bash scripts/brain.sh key set

# 3. Encrypt the existing plaintext database (backup-first, atomic)
scripts/brain.ps1 encrypt --execute   # POSIX: bash scripts/brain.sh encrypt --execute

# 4. Verify
scripts/brain.ps1 status         # expect: availability_status: ok, encryption_status: unlocked
```

**Scope — single-user only:** Encryption is per-install. Shared-brain installs (multiple DZP projects sharing one `brain.db`) cannot use encryption in v9.8.1 — the `encrypt` command will refuse when a shared ledger is detected. Multi-install shared-key support is deferred to v9.9.x.

**Residuals to clean up after encrypting:**

- `*.pre-encrypt.*.bak` — the plaintext backup created by `brain encrypt --execute`. Securely delete it once you have verified the encrypted brain is healthy (`brain status` reports ok).
- `memories/*.jsonl` export snapshots — these are written in plaintext by `brain export`. Keep them encrypted or delete them when no longer needed.
- **Windows salt-ACL caveat:** The Argon2id salt file written to the data dir is ACL-restricted to the current user on Windows. On non-Windows hosts the salt file falls back to `0600` permissions; verify with `ls -l` if you are on a shared system.

---

## 📚 Documentation Structure

### Core Protocol
- **[CLAUDE.md](CLAUDE.md)** - Primary protocol authority (START HERE)
- **[protocol/CLAUDE.md](protocol/CLAUDE.md)** - Compatibility pointer/stub (redirects legacy entrypoints to the root file since v9.11.0)
- **[AI_INSTRUCTIONS.md](AI_INSTRUCTIONS.md)** - Complete installation guide for AI assistants
- **[protocol.config.yaml](protocol.config.yaml)** - Configuration settings

### Agent Files
- **[protocol/*.agent.md](protocol/)** - Individual agent specifications (10 files, including Toji)

### Procedures & Modules
- **[protocol/gojo-procedures/](protocol/gojo-procedures/)** - Mission Control operational procedures
- **[protocol/modules/](protocol/modules/)** - Shared protocol modules (safety, escape paths, etc.)

### Skills
- **[protocol/skills/](protocol/skills/)** - Skill definitions and registry

### Documentation
- **[docs/guides/](docs/guides/)** - Usage guides and tutorials
- **[docs/installation/](docs/installation/)** - Installation and implementation guides
- **[docs/reference/](docs/reference/)** - Reference documentation

### State Management
- **[.protocol-state/](/.protocol-state/)** - Runtime state files (JSON, logs, checkpoints)
- **[.dzp-domain/](/.dzp-domain/)** - Domain record (Gojo + Sukuna only)

---

## 🔄 Workflow Example

**Implementing a New Feature** (Tier 2 - Standard):

1. **Start Session**:
   ```bash
   /session start
   ```

2. **Invoke Yuuji for Implementation**:
   ```bash
   Read protocol/yuuji.agent.md and implement password reset feature tier 2
   ```

3. **Yuuji's TDD Workflow**:
   - Writes failing tests first
   - Implements feature to pass tests
   - Routes to Megumi for security review via `@security-review`

4. **Megumi's Security Review**:
   - Reviews against OWASP Top 10
   - Documents findings in security-review.md
   - Routes remediation to Yuuji via `@remediation-required` if issues found

5. **Completion**:
   - Tests pass, security clean
   - Dev notes updated
   - Session checkpoint via `/session update`

---

## 🛡️ Safety Features

**Emergency Stop Protocol**:
- Immediate work halt on user command
- State preservation in `.dzp-killswitch/`
- Resume from last checkpoint

**Escape Paths**:
- All agents have fallback strategies
- Never hang or fail silently
- Always ask rather than guess

**Session Monitoring**:
- 4-hour initial alert
- 6-hour critical threshold (high-risk operation blocking)
- 8-hour maximum (read-only mode enforcement)

**Validation**:
- Protocol validation via `scripts/validate-protocol.py`
- Pre-commit hooks for state file schema compliance
- GitHub Actions workflow for CI validation

---

## 📜 Version History

Release history, per-version changes, and migration notes live in the dedicated changelog files — not in this README:

- **[CHANGELOG.md](CHANGELOG.md)** — full, dated changelog for every release.
- **[VERSION.md](VERSION.md)** — per-release summaries and the current protocol version.

---

## 🔗 Links & Resources

**Canonical Source**: https://github.com/DewyHRite/Domain-Zero-Protocol

**Documentation**:
- [Installation Guide](docs/installation/IMPLEMENTATION_GUIDE.md)
- [DZP Cortex Guide](docs/guides/DZP_CORTEX.md)
- [Quick Start](PROTOCOL_QUICKSTART.md)
- [FAQ](docs/FAQ.md)
- [Security Policy](SECURITY.md)

**Agent Specifications**:
- [Gojo (Mission Control)](protocol/gojo.agent.md)
- [Yuuji (Implementation)](protocol/yuuji.agent.md)
- [Megumi (Security)](protocol/megumi.agent.md)
- [Nobara (Creative/UX)](protocol/nobara.agent.md)
- [Todo (Database)](protocol/todo.agent.md)
- [Maki (Performance)](protocol/maki.agent.md)
- [Panda (Build/CI)](protocol/panda.agent.md)
- [Inumaki (API)](protocol/inumaki.agent.md)
- [Sukuna (System Updates)](protocol/sukuna.agent.md)

---

## 📜 License

Domain Zero Protocol is released under the MIT License. See [LICENSE](LICENSE) for details.

---

## ⚖️ Legal

Domain Zero Protocol is an independent project **inspired by** Jujutsu Kaisen — it is **not
affiliated with, endorsed by, or sponsored by** Gege Akutami, Shueisha, MAPPA, or any other
rights holder of the franchise. Character names and themed terminology are used solely as
naming inspiration for AI agent roles. See [NOTICE.md](NOTICE.md) for the full disclaimer.

---

## 🤝 Contributing

Contributions welcome! Please read the contribution guidelines and submit pull requests to the canonical repository.

---

**Domain Zero Protocol v9.13.1**
**AI-Assisted Development Done Right**
