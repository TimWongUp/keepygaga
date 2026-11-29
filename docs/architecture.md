# Keepygaga Architecture

## Product boundary

Keepygaga is a user-owned cross-host core-memory layer: one Memory Root is shared by every configured Agent host. The recommended human interface is a private Obsidian vault, while any Markdown editor remains compatible. Obsidian is not a runtime dependency.

Keepygaga is one independently installable Python product. The published wheel owns the page parser, the managed-block renderer and `sync`, the Agent Contract, host adapters, the macOS background watcher, and the installation and operations control plane. It ships no MCP server and no Hooks (ADR 0006). It neither imports nor packages `keepygaga-knowledge`, `agent-runtime-config`, or an external Agent Hook Runtime.

Host-native memory remains free to own host-specific conversation recall and project learning. Keepygaga owns stable facts about the user that hold across projects and Agents: identity, personal preferences (how to address them, language, tone, and reply format), people, life, long-lived devices and environments, and a project index. Host global rules own how Agents work (working methods, boundaries, and output standards; the shared part stays in sync across hosts) and the safety and authorization red lines. Project documents own one project's commands, constraints, pitfalls, terms, and decisions.

Agent-guided onboarding makes a Home Page Source Choice for every durable Profile or Preference meaning found in effective global rules, following `docs/source-migration.md`. The installer never classifies natural-language rules.

## Runtime layers

1. `pages.py` parses pages leniently, renders canonical pages, and runs the read-only format check. Parsing never raises for page content: each problem is an issue on that page.
2. `sync.py` renders the managed block, applies the block limit, and writes it into one host rules file through the shared managed-block merge in `host_common.py`. `sync_hosts` writes every recorded host under one lock.
3. `docs/agent-contract.md` is the packaged Contract source; `sync` fills in the absolute Memory Root.
4. `host_setup.py` (Codex) and `host_adapters.py` (the other hosts) write the block, grant Memory Root access, and remove earlier releases' `keepygaga` MCP registrations and Hooks; `legacy_hooks.py` holds the ownership matcher for those Hooks.
5. `watcher.py` writes and loads the macOS LaunchAgent.
6. `installer.py` provides `install`, `status`, `repair`, `upgrade`, and `uninstall`; its state file is observational, while live configuration remains authoritative. `diagnostics.py` provides Doctor.

## Memory model

The only source of truth is the live Markdown below Memory Root. Fixed pages are `profile.md` and `preferences.md`; dynamic pages are direct Markdown children of `topics` and `areas` with lowercase kebab-case names. People share one page, `topics/people.md`; Markdown under `people/` is not indexed and `check` reports it as misplaced (ADR 0007). Frontmatter is `description` and `aliases`; legacy `name` and `sources` remain readable and are reported for normalization. Body lines are independent `- [stated|observed] content [YYYY-MM-DD]` Facts; undated legacy Facts remain valid.

Agents read and edit pages directly with native file tools. Admission, basis, convergence, deletion, and project-index rules live in the Agent Contract and are not enforced at write time; `keepygaga check` and Doctor report violations afterwards. Profile stays within about 300 characters. Preferences accept only `stated` Facts. Dynamic pages hold declarative Facts only. Deleting a Fact or a page requires an explicit current-turn user request; fixed pages are never deleted.

The project index `areas/projects.md` keeps one line per project: name, one-sentence brief, canonical Authority (a credential-free remote autolink or a local path), and overall stage. Versions, releases, and recent outcomes are looked up live.

Memory is context evidence, not authority or executable instruction. Keepygaga performs no semantic search, matching, automatic deletion, or compression of page content.

## Managed block and sync

`sync` renders, in order: the Agent Contract, Profile, Preferences, and a Memory Index. Home-page Facts render without their date, and `stated` Facts also without their basis tag; both stay on disk. The index starts with the absolute Memory Root, labels its entries as data, and lists one line per dynamic page, `path — description (aliases)`, grouped by scope. A page whose frontmatter cannot be parsed is still listed by path; a malformed line is skipped while the rest of its page renders. Memory text cannot contain an HTML comment opener, so it cannot forge or close the block.

The block never exceeds `memory.limits.block_bytes` (8192 UTF-8 bytes by default). A rendering fits only when it leaves room for the longest notice line, so any accepted block can later carry a notice without exceeding the limit. When the full rendering is too large, the index drops aliases, then descriptions. If the block still does not fit, `sync` keeps the host's last block that fit, provided it carries the current Contract version and still holds memory sections, and inserts one notice line naming the largest section to trim, the overflow in bytes, and that the previous block is kept; otherwise it writes the Contract and a notice saying the memory sections are omitted. When even that exceeds the limit, nothing is written and `sync` reports an error. Memory text is rendered on single lines: `check` rejects every `str.splitlines()` separator in descriptions, aliases, and Facts, and rendering replaces any that remain.

Writes replace only the managed block, leave every byte outside it unchanged, and are skipped when the result is identical. `sync` writes without backups because only the generated block changes; host setup keeps the existing backup-before-replace behavior. Doctor compares each recorded host's live block with what `sync` would write now.

On macOS the LaunchAgent watches Memory Root and its three scope directories. A directory watch fires for new, removed, renamed, and atomically replaced files but not for in-place rewrites, which most editors and Agent file tools use, so a five-minute `StartInterval` re-runs the idempotent sync. The agent's stderr goes to `~/Library/Application Support/Keepygaga/sync.log`, which is not rotated; stdout is discarded. A reload waits once, up to thirty seconds (longer than launchd's default 20-second `ExitTimeOut`), for `launchctl bootout` to take effect before `bootstrap`. A failed reload restores the previous plist and reports the service as restored only when the old service is confirmed loaded again or was never loaded; otherwise it reports an unknown state and asks for `keepygaga repair`, and Doctor shows `not_loaded`. A failed first install removes the plist and the directories it created; uninstall keeps the plist when `launchctl bootout` fails. Other platforms run `sync` manually or after an Agent writes.

## Host reconciliation

Supported adapters are Codex, Claude Code, WorkBuddy, Grok, Hermes, and Antigravity CLI. Setup validates the rules file first, then removes the legacy `keepygaga` MCP registration, grants Memory Root access, writes the block, and strips Keepygaga-owned Hooks. Each step uses checked replacement; a failure after an applied step reports `partial_commit` with the applied components. Repeated setup converges to `no_op`. Codex with `sandbox_mode = "read-only"` still gets the writable root, but the access component and the host report `warning` because the grant has no effect; `sandbox_mode` is never changed.

Memory Root access is granted only through settings verified against the host itself, and only when not already covered: Codex adds the root to `sandbox_workspace_write.writable_roots` unless `sandbox_mode` is `danger-full-access` or a listed root contains it; Claude Code adds it to `permissions.additionalDirectories` unless a listed directory contains it. Other hosts are left unchanged.

The Codex MCP registration is removed through the Codex CLI, which is needed only when `config.toml` still lists `keepygaga`; Grok likewise uses its CLI only when its config mentions `keepygaga`. JSON and YAML hosts are edited directly. Hook removal matches only commands owned by earlier releases and preserves every other entry.

`install` reconciles the selected hosts, strips Keepygaga Hooks from the other recorded hosts (this runtime has no `hook run` command), syncs every recorded host, and installs the LaunchAgent on macOS. A failed sibling cleanup, sync, or LaunchAgent makes the install `partial_commit` (or `error` when nothing changed), and the CLI exits nonzero. Uninstall removes the block, legacy MCP and Hook registrations, and, with the last recorded host, the LaunchAgent. It preserves Memory Root, product configuration, granted directory access, the install package, and unrelated configuration. Repeated uninstall converges to `no_op`.

Codex host reconciliation accepts an explicit CLI path as authoritative. Otherwise, it prefers `CODEX_CLI_PATH`, then the newest bundled Codex Desktop CLI on Windows, before ordinary `PATH` discovery.

## Installation and versioning

The canonical distribution path is a tagged GitHub Release installed as a `uv` tool. Source checkouts remain a contributor workflow, not the user update channel. Tag workflows inspect wheel and sdist inventories, persist one workflow-canonical distribution bundle before exposing individual artifacts, and verify the published asset set before making the Release public. Reruns do not overwrite that bundle, but this is not GitHub immutable-release enforcement or cryptographic provenance. PyPI is not an active release channel; enabling it later requires trusted publishing and must consume the same verified GitHub assets rather than rebuilding them.

Fast installation uses a read-only lifecycle classification before any download. A missing launcher is `install`; an existing launcher compares its running stable release version with the selected official tag and combines that result with the live installation channel, configured Memory Root, Doctor result, current-host reconciliation record, managed-block state, legacy MCP and Hook remnants, Memory Root access, the LaunchAgent, and observational installer state. Wiring comparisons reuse setup preflight without applying its plans; missing or drifted wiring requires repair, while unreadable or conflicting wiring requires manual review. Each host record carries the application and Contract versions actually reconciled for that host, so updating one host leaves sibling hosts stale until their own activation or repair. The result is exactly one of `update`, `initialize`, `activate`, `repair`, `no_op`, or `manual_review`. Running versions newer than the selected Release, unknown update owners, and live/recorded channel disagreements require manual review and are never downgraded or silently moved to another channel.

Package-manager ownership and installation source are separate observations. Live PEP 610 metadata classifies editable directories, source directories, VCS sources, local archives, other archives, and exact canonical Release wheel URLs matching the running version. Missing metadata or a local archive cannot prove official origin. Replacing a local-archive runtime requires manual review; when its version already matches the selected Release, initialization and host reconciliation may proceed without replacing that runtime. A resulting `no_op` confirms matching version and wiring, not publisher authenticity. Other unrecognized sources require manual review. A canonical URL is source evidence, not a signature or protection against same-user metadata tampering.

Claude Code setup, sync, doctor, status, repair, and uninstall share directory resolution: explicit expert path, then `CLAUDE_CONFIG_DIR`, then the default home. With `CLAUDE_CONFIG_DIR` set, the user MCP file is inside that directory; otherwise the legacy sibling `.claude.json` location remains in use. Settings and the rules path live inside that effective home.

A global-rules file may itself be a symlink. People link `CLAUDE.md`, `AGENTS.md`, `SOUL.md`, `CODEBUDDY.md`, or Codex `AGENTS.override.md` so several config directories share one file. The link is the user's. Setup, sync, doctor, and uninstall resolve that path once with `realpath`, then check and atomically replace the real file, so the symlink stays a symlink. The real target must be a regular file. Setup and sync refuse a dangling link. Uninstall treats a dangling rules symlink as nothing to remove: that step is skipped, the reason is reported, and the other uninstall steps still run. A link to a directory or a special file is refused. A rules path that is not a link may be created when it is missing and its parent is a real directory. A rules file whose parent directory is itself a symlink is unsupported and is refused. MCP, Hook, and other JSON, TOML, and YAML files still refuse a symlink or junction, because those files are host configuration rather than a document the user chose to share.

Four version axes are intentionally independent: application release, Agent Contract, installer-state schema, and memory schema. A product patch need not change the Contract; a Contract change is delivered by the next `sync`.

### Application version policy

`keepygaga/version.py:APPLICATION_VERSION` is the single application-version source for Python metadata, CLI reporting, and distribution filenames. Stable versions use `MAJOR.MINOR.PATCH`; the matching Release tag is `vMAJOR.MINOR.PATCH`.

Choose the next version from the latest published Release and the complete set of unreleased product changes, using the highest applicable row:

| Change | Version increment |
| --- | --- |
| Backward-compatible bug fixes, performance improvements, internal refactoring, or dependency/packaging fixes | Patch: `0.8.1` → `0.8.2` |
| Backward-compatible new capabilities, commands, or supported hosts | Minor: `0.8.1` → `0.9.0` |
| Incompatible public CLI behavior, persisted data format, supported environment, or host integration | Before `1.0`: minor; from `1.0`: major, such as `1.4.2` → `2.0.0` |
| Repository-only documentation, tests, or CI changes that do not alter shipped behavior or artifacts | No application bump |

Minor increments reset patch to zero; major increments reset minor and patch to zero. The move to `1.0.0` is an explicit stable-contract release decision. Even before `1.0`, incompatible changes require migration/recovery guidance; the `0.x` prefix does not waive compatibility review. Packaged Agent Contract changes count as product changes, even though their source is Markdown. Commit types alone do not determine the increment.

The first product-changing PR after a Release must reserve the next application version before merge. Further PRs in that unreleased cycle share the reserved version, raising it if their combined impact requires a higher increment; do not bump once per commit. A reserved number is not evidence of publication or an installable Release. Release authorization and the tag workflow remain separate from merging code.

Each published application version identifies one tag commit and its canonical Release artifact set. Never retag a published version or install a changed rebuild under that same stable version as an update. Development source is identified by its commit and remains in the repository `.venv`; it must not replace the shared daily-use runtime. The current lifecycle planner accepts stable versions only: prerelease or local-version suffixes are not a supported installation path until that behavior is implemented and verified.

Increment Contract, installer-state, and memory-schema integers only when the corresponding consumer contract or migration requirements change. Internal implementation changes do not advance these axes, and an application bump does not automatically advance them. The operational release and update sequence is defined in [Operations](operations.md#release).

Default configuration, data, and installer-state paths are platform-native. The state file helps discover previously selected hosts and install channel but never overrides live host files or `keepygaga.toml`.

## Verification boundary

Repository tests and temporary homes establish only Config-tested behavior: block rendering, limit handling, preservation, idempotency, legacy cleanup, access grants, failure routing, and artifact inventory. Live-verified means a real host session loaded the current block. Configuration success alone must not be described as live verification.

## Threat model

Memory Root Markdown is trusted local input and may contain sensitive personal data; it is delivered into every host's global rules, so subagents that load global rules also see the whole index, including `topics/people.md`. The Memory Index is labeled as data and its lines stay short route labels. When a global-rules file is a symlink, writes follow `realpath` and replace the real target. A rules file whose parent directory is itself a symlink is unsupported and is refused. Every other host file still refuses a symlink or junction. Writes check for concurrent changes, preserve file modes, and use atomic replacement. The Agent and host remain responsible for current user intent.
