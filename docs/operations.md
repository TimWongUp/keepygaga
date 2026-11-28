# Keepygaga Operations

## Installation and operations control plane

The `keepygaga` CLI installs and maintains the product; it is not the routine interface for browsing or editing memory. Users inspect, correct, and organize the shared Memory Root in Obsidian or another Markdown editor, and Agents edit it with their native file tools.

The recommended entry is the [Agent Fast Install To-do](agent-install.md). It checks the launcher and installed version first, selects exactly one lifecycle branch, and touches only the current host. Existing valid configuration and memory bypass initialization. The separate [Home Page source migration](source-migration.md) is loaded only for first initialization or a concrete duplicate.

Download `keepygaga-X.Y.Z-py3-none-any.whl` and `SHA256SUMS` from the same latest GitHub Release to private, non-symlinked paths. Rehash the exact wheel immediately before installing that same absolute path with `uv tool install /absolute/private/path/keepygaga-X.Y.Z-py3-none-any.whl`, then run `uv tool update-shell`. SHA-256 detects corruption or asset mismatch; it is not a signature, provenance proof, publisher authentication, or verification of dependencies resolved from the package index. Restart the terminal so the tool directory is on `PATH`, then run `keepygaga install`. Interactive installation prompts for the Memory Root before host selection. An existing configured root is reused automatically when adding another host. Non-interactive first installation requires `--yes`, one or more explicit `--host` values, and an explicit `--memory-root` only when reusing a private, trusted tree.

- `keepygaga sync` writes the managed block into every recorded host and reports the block size, limit, index level, and any over-limit notice. It writes nothing when the block is unchanged.
- `keepygaga check` reports format issues per page without changing anything. It exits nonzero only for errors; legacy frontmatter and a long Profile are reported without failing.
- `keepygaga doctor --json` reports configuration, memory format, block size, each recorded host's block as `current`, `stale`, `missing`, or `conflict` (a host whose rules path cannot be resolved is `conflict` without hiding the others), and on macOS the LaunchAgent as `current`, `stale`, `missing`, `not_loaded`, or `launcher_unavailable`, with the path of its stderr log. Format issues and stale blocks are warnings; an unreadable configuration or a delivery check that cannot run is an error.
- `keepygaga status` reads live config and Doctor and reports, per recorded host, the block state, legacy-wiring and access state (`wiring`), and the LaunchAgent. `keepygaga status --latest-version TAG --host HOST` additionally returns one read-only `lifecycle.action`: `update`, `initialize`, `activate`, `repair`, `no_op`, or `manual_review`. The Agent classifies a missing launcher as the separate `install` action.
- `keepygaga repair --yes` reruns idempotent reconciliation for recorded hosts, including the sync and the LaunchAgent.
- `keepygaga uninstall --yes` removes recorded host wiring while preserving config, memory, and granted directory access.
- `keepygaga host setup|uninstall HOST` remains the deterministic expert path.

Custom config files have separate install-state files. When the legacy shared state belongs to a custom config, installing the default config is blocked before any host or memory writes. Inspect the recorded config path and move the legacy file to its config-specific state path (for example, `install-state.a.toml.json` for `a.toml`) only after confirming that destination is absent and no installer is running. If the destination exists, inspect both records and resolve the conflict explicitly; do not overwrite either.

Install state is discovery evidence only. If it disagrees with a host's live configuration, the host file wins. The macOS LaunchAgent is per user and runs `sync` with the config path recorded at install time; installing with another config replaces it.

The optional `[memory.limits] block_bytes` value sets the block limit. New installations write the default; repair and upgrade preserve existing configuration bytes. Retired Store quota fields from earlier releases are accepted and ignored. Invalid values fail with the exact field instead of falling back silently.

To update through the current GitHub Release channel, download the newer wheel and matching `SHA256SUMS`, rehash the exact absolute wheel path, set `UV_TOOL_DIR` to the `lifecycle.tool_root` returned by planned `status` for that command, run `uv tool install --force /absolute/private/path/keepygaga-X.Y.Z-py3-none-any.whl`, then run `keepygaga install --yes --host HOST`. Because this runtime has no `hook run` command, `install` also strips Keepygaga Hook commands from the other recorded hosts and reports each result under `sibling_hooks`; it then syncs every recorded host. Their MCP registrations and access settings are unchanged until their own repair, so hosts whose record differs from the running release are listed as `stale_hosts`; run `keepygaga repair --yes` when every recorded host should be reconciled. `keepygaga upgrade`, with or without `--yes`, returns `manual_review` and a nonzero exit code without changing runtime, state, or hosts.

### Upgrading from an MCP release

The first `install` or `repair` with this release removes the `keepygaga` MCP registration and Keepygaga Hooks, replaces the old Contract block with the new managed block, grants Memory Root access, and installs the LaunchAgent. Memory pages are not rewritten: legacy `name` and `sources` frontmatter stays readable, and `keepygaga check` lists the pages to normalize. Restart each host so it reloads its global rules.

## Repository verification

Run the smallest relevant tests first, then the complete gates:

```shell
uv run pytest -q
uv run ruff check .
uv run pyright
uv run python scripts/smoke_sync.py
uv build
uv run python scripts/check_distribution.py dist/*
```

The sync smoke uses a temporary home, config, and Memory Root and never runs `launchctl`; it proves install, rendering, idempotency, both index compression levels, over-limit retention of the last block, and uninstall. Distribution inspection proves that the packaged Contract is present and current, the sdist includes the core-memory contract manifest and distribution checker, and retired MCP or Hook code and split Knowledge code are absent. Ruff gates cyclomatic complexity at 10.

Every test runs under the autouse temporary-home fixture in `tests/conftest.py`, which also replaces `launchctl`; install and sync write recorded hosts' global rules and would otherwise touch the real home.

Host-adapter changes additionally need temporary-home setup/setup and uninstall/uninstall cycles. The second invocation must be `no_op`; unrelated MCP registrations, global-rule bytes outside the managed block, and unrelated Hooks must survive. Corrupt blocks, duplicate keys, and symlinks remain required risk cases.

Temporary homes prove only Config-tested behavior. Real host verification must confirm that a new session of that host loads the current block.

## Failure routing

- Invalid config or Memory Root: run Doctor, fix the exact live path, and retry. Do not initialize over invalid existing content.
- Format issues: run `keepygaga check` and fix the listed pages; rendering continues meanwhile.
- Over-limit notice: trim the named page or raise `block_bytes` deliberately, then run `keepygaga sync`.
- Stale host block: run `keepygaga sync`; if it persists, run Doctor and inspect the host rules file.
- `partial_commit`: treat reported components and backups as live evidence, inspect them, then rerun the same idempotent operation.
- Contract marker corruption or duplicate managed blocks: fail closed and repair the exact host rules file manually.
- Legacy MCP removal failure: inspect the host CLI path and its config file; Codex and Grok need their CLI only when a `keepygaga` registration remains.
- After explicit wheel replacement, verify the selected version through a fresh installed launcher before reconciling the intended hosts.
- Installer subprocess capture always decodes package-manager and host CLI output as UTF-8. Missing stdout/stderr is treated as empty.

Doctor reports non-sensitive metadata only. `ok` means applicable checks passed, `warning` requires reading the individual check, and `error` blocks setup.

## Release

Apply the [application version policy](architecture.md#application-version-policy) before preparing a release or updating installed hosts:

1. Compare all unreleased product changes with the latest published Release and confirm the reserved version has the required increment. Change only `APPLICATION_VERSION` for the application number and refresh `uv.lock` with `uv lock`; independently change a contract/schema version only when its own compatibility boundary changed.
2. Complete the relevant validation and PR review, then merge the release candidate through the normal branch workflow. A merge or a version edit does not publish anything.
3. With explicit release authorization, create the matching tag on the verified commit and wait for the tag workflow to publish the canonical assets successfully. Never move an existing release tag or replace its assets with a different build. A correction to published product code needs a new version.
4. Update daily-use hosts from that Release's wheel and matching `SHA256SUMS`, through the detected installation owner, then reconcile the requested hosts and verify their managed blocks. Report the installed Release version and any host reload still required.

If requested changes are merged but not released, report that they are unreleased and complete any already-authorized release preparation. Obtain release authorization only when it is missing; do not substitute a local wheel or mutable `main` build for the daily-use installation. Contributor checks run in the repository `.venv` and report the source commit plus its unreleased status. A local build's version string alone must never be presented as proof that it is an official Release.

Release tags are `v<application-version>`. The tag workflow reruns tests and static checks, builds wheel and sdist, verifies inventory, and creates a GitHub Release containing the two distributions, a workflow-canonical all-in-one distribution bundle, and `SHA256SUMS`. The bundle becomes canonical as soon as it is uploaded to the draft: a failed run resumes from that bundle, uploads only missing individual assets, verifies existing assets byte-for-byte, and publishes only after the asset set is internally consistent. Workflow reruns never overwrite or delete existing release assets; this policy is not GitHub immutable-release enforcement or cryptographic provenance. Protect the `v*` tag namespace before the first tag. PyPI publishing is not enabled; adding it later requires a trusted publisher and must consume the verified GitHub Release assets without rebuilding them. Never add a publishing token to the repository.
