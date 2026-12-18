<!-- [CORE FILE] - Domain Zero Protocol v9.13.0 -->
# Harness agent stubs (template set)

Claude Code resolves a subagent by name from `~/.claude/agents/<name>.md` (user level) or `.claude/agents/<name>.md` (project level). These ten templates (`gojo`, `yuuji`, `megumi`, `nobara`, `todo`, `maki`, `panda`, `inumaki`, `sukuna`, `toji`) are the supported source for those stubs (`ISS-HARNESSSTUBS-9.13.0-001`, AMD10-111).

## Install

Copy the templates into the agents folder of your choice:

```bash
mkdir -p ~/.claude/agents
cp docs/installation/agent-stubs/*.md ~/.claude/agents/
```
Remove `README.md` from the destination if it was copied (it is not a stub).

## Design

- **Pointer-only bodies.** A stub names its agent file and nothing else; it restates no role text, rules or version, so it cannot go stale the way the old stubs did (they carried v8.13.0 role text long after the agent files changed).
- **`tools:` mirrors the agent file's frontmatter** (mapped to Claude Code tool names). A difference is a defect in the stub. Gojo's stub binds real tools, not the `vscode/*` namespace, which does not bind as a Claude Code subagent. Megumi's `edit` is declared in her agent file but has never been issued by the harness, so her stub lists it for parity only.
- **`model:` follows `protocol.config.yaml` `ai.model_policy`**: `opus` for the reasoning tier (gojo, megumi, sukuna, toji), `sonnet` for the standard tier. Re-check after any model-policy review.

## Refresh

Re-copy the templates whenever an agent file's `tools:` list or the model policy changes. There is no automatic drift check yet; it is a tracked follow-up under `ISS-HARNESSSTUBS-9.13.0-001`, so compare `tools:` by hand until it exists.
