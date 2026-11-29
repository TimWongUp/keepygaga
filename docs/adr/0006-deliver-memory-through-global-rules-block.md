# ADR 0006: Deliver memory through a synced global-rules block

- Status: Accepted
- Date: 2026-11-28
- Supersedes: ADR 0001, ADR 0004
- Amends: ADR 0003 (MCP server and Hooks), ADR 0005 (who writes the Fact date)
- Amended: 2026-11-28 — working methods belong to host global rules, not Preferences.
- Amended: 2026-11-29 — people scope folded into topics/people.md (ADR 0007).

## Context

Core memory is about twenty small Markdown pages owned by one user. Serving them through an eight-tool MCP server, versioned mutations, a global lock, and three Hook capabilities costs more in schema size, host wiring, and drift repair than the data it protects. Every connected host already reads one global-rules file at session start and again after compaction, and Keepygaga already owns a managed block in each of them. Grok cannot inject Hook output into model context at all, so Hook delivery could never be uniform.

## Decision

Keepygaga stops shipping an MCP server and Hooks. Agents read and write the Memory Root directly with their native file tools, and the installer grants each host write access to the Memory Root when the host does not already have it.

`keepygaga sync` renders one managed block and writes it into the global-rules entry of every recorded host, replacing only that block. The block contains, in order:

1. The Agent Contract (about ten rules).
2. Profile.
3. Preferences.
4. A Memory Index: one line per dynamic page, `path — description (aliases)`, grouped by scope, under the absolute Memory Root and marked as data.

A per-user background watcher (a LaunchAgent on macOS) runs `sync` when the Memory Root changes, so Agent writes and manual Obsidian edits both propagate. The Contract also tells Agents that they may run `sync` after writing. `keepygaga doctor` reports stale blocks. `keepygaga check` reports format errors. A malformed page is reported, not blocked, and never breaks rendering of the other pages.

The memory model narrows with the new delivery:

- **Ownership.** Keepygaga holds facts about the user that hold across projects and Agents: identity (Profile), personal preferences (how to address them, language, tone, and reply format; conditional ones start with their trigger), people, life, long-lived devices and environments, and a project overview index. Host global rules hold how Agents work (working methods, boundaries, and output standards; shared parts stay synced across hosts) and the safety and authorization red lines. Project documents hold project commands, constraints, pitfalls, terms, and decisions. Host built-in memories must not duplicate any of these. Task state, plans, one-off results, secrets, and anything recoverable from code, configuration, or Git are not written.
- **Profile** is a short introduction, at most about 300 characters, with no limit on the number of Facts. Other background moves to dynamic pages.
- **Preferences** accept only `stated` Facts. A conditional preference starts with its trigger ("when doing X, …"). Preferences never widen permissions or override host red lines.
- **Dynamic pages** contain declarative Facts only. A Fact that refines, corrects, or contradicts an existing one replaces it in place; an unresolved conflict is not written. Deleting a Fact or a page requires an explicit current-turn user request. Fixed pages are never deleted.
- **Project index** `areas/projects.md` keeps one line per project: name, one-sentence brief, canonical Authority, and overall stage (prototype, in daily use, frozen, or retired with its destination). Versions, releases, and recent outcomes are looked up live, not remembered.
- **Frontmatter** is `description` and `aliases`. `name` is dropped and remains readable on legacy pages.
- **Hard limit.** The rendered block never exceeds 8 KB of UTF-8, and `sync` never writes a larger one. When the rendering is too large, `sync` first shrinks the Memory Index: it drops aliases, then descriptions, leaving bare paths, because pages remain readable from disk. If the block still exceeds the limit, `sync` keeps the last block that fit and adds one notice line saying which page is over and by how many bytes, so every session sees that memory must be trimmed. `doctor` reports the same condition. Raising the limit is a configuration change the user makes explicitly.

## Considered options

- **A two-tool write MCP with line-level compare-and-swap, keeping native reads.** Rejected for simplicity. Native editors already require a prior read and an exact match, two concurrent writers to one page are rare for a single user, and Obsidian file recovery covers mistaken edits.
- **Hook injection at session start.** Rejected: Grok cannot deliver it, compaction recovery needs extra wiring, and it is a second delivery path beside global rules.
- **Pre-write snapshots, or an out-of-vault Git history.** Rejected together with the Store that would have produced them.
- **Splitting Preferences into always-on and conditional pages.** Rejected. Trigger-first wording handles over-application without another page to route to.

## Consequences

- Index descriptions now sit inside global rules and carry instruction-level weight. The block labels the index as data, and its lines stay short route labels.
- Subagents that load global rules also see the `people/` index; it can no longer be withheld from them.
- Changes made during a session are visible from the next session, as before.
- A host global-rules file grows by the rendered block, about 7 KB today, to roughly 19 KB. This stays under the documented size limits found so far (Codex `project_doc_max_bytes` 32 KiB, Antigravity CLI 24 KB per rules file); each host's actual limit for its global entry is verified during implementation.
- An over-limit Profile or Preferences page freezes delivery of the block at its last good version until the page is trimmed. Edits stay on disk, but no session sees them until then.
- Format, admission, and per-page capacity rules lose Store enforcement. They become Contract rules, checked after the fact by `check` and `doctor`.
- Implementation must:
  - remove the eight-tool constraint, the MCP instructions, the Hook adapters, and the Store mutation path;
  - update `AGENTS.md`, `CONTEXT.md`, `docs/architecture.md`, `docs/operations.md`, and `docs/agent-contract.md`;
  - move `contracts/core-memory-v1` to v2 while keeping legacy pages readable;
  - have `uninstall` remove the block, the watcher, and the MCP and Hook registrations installed by earlier versions.
