#!/usr/bin/env python3
"""End-to-end sync smoke against a temporary home, config, and Memory Root.

Covers install, rendering, idempotency, index compression, over-limit retention, and
uninstall. It never touches the real home: HOME and every host home are temporary, and
`launchctl` is replaced so no LaunchAgent is loaded.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _fake_launchctl(*arguments: str) -> subprocess.CompletedProcess[str]:
    # Nothing is ever loaded; bootstrap and bootout succeed without side effects.
    code = 113 if arguments[0] == "print" else 0
    return subprocess.CompletedProcess(["launchctl", *arguments], code, "", "")


def _set_limit(config_path: Path, limit: int) -> None:
    text = config_path.read_text(encoding="utf-8")
    head, _, _ = text.partition("block_bytes =")
    config_path.write_text(f"{head}block_bytes = {limit}\n", encoding="utf-8")


def _summary(result: dict[str, object]) -> dict[str, object]:
    block = result["block"]
    assert isinstance(block, dict), result
    return block


def _block(rules: Path) -> str:
    from keepygaga.host_common import parse_managed_block

    block = parse_managed_block(rules.read_text(encoding="utf-8"), source=str(rules))
    assert block is not None, "managed block missing"
    return block.text


def _write_page(
    root: Path, path: str, description: str, aliases: str, fact: str
) -> None:
    target = root / path
    target.write_text(
        f'---\ndescription: "{description}"\naliases: [{aliases}]\n---\n\n{fact}\n',
        encoding="utf-8",
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="keepygaga-smoke-") as raw:
        home = Path(raw).resolve()
        for variable in ("HOME", "USERPROFILE"):
            os.environ[variable] = str(home)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("CODEX_HOME", None)
        config_path = home / "config.toml"
        root = home / "agents-memory"
        rules = home / ".claude" / "CLAUDE.md"
        rules.parent.mkdir()
        rules.write_text("# Personal rules\n", encoding="utf-8")

        from keepygaga import installer, sync, watcher

        watcher._launchctl = _fake_launchctl  # type: ignore[assignment]

        installed = installer.install(config_path, root, ["claude-code"])
        assert installed["status"] == "applied", installed
        expected_watcher = "applied" if watcher.supported() else "skipped"
        assert installed["watcher"]["status"] == expected_watcher, installed  # type: ignore[index]
        (root / "profile.md").write_text(
            '---\ndescription: "profile"\naliases: []\n---\n\n'
            "- [stated] Smoke user lives in a temporary directory. [2026-11-28]\n",
            encoding="utf-8",
        )
        _write_page(
            root,
            "topics/tea.md",
            "Tea preferences",
            '"drinks"',
            "- [stated] Likes oolong.",
        )
        (root / "people" / "broken.md").write_text(
            "not frontmatter\n", encoding="utf-8"
        )

        first = sync.sync_hosts(config_path)
        assert first["status"] == "applied", first
        block = _block(rules)
        assert rules.read_text(encoding="utf-8").startswith("# Personal rules\n")
        assert "## Agent Contract" in block and str(root) in block
        assert "Smoke user lives in a temporary directory" in block
        assert "- topics/tea.md — Tea preferences (drinks)" in block
        assert "- people/broken.md\n" in block, "malformed page must still be indexed"

        again = sync.sync_hosts(config_path)
        assert again["status"] == "no_op", again
        print("render and idempotency ok")

        for index in range(30):
            _write_page(
                root,
                f"areas/area-{index}.md",
                "A deliberately long description for compression " * 2,
                '"alias-one", "alias-two"',
                "- [observed] Filler.",
            )
        assert _summary(sync.sync_hosts(config_path))["index"] == "full"
        full_size = sync.size_of(_block(rules))
        _set_limit(config_path, full_size - 1)
        no_aliases = _summary(sync.sync_hosts(config_path))
        assert no_aliases["index"] == "no_aliases", no_aliases
        assert " (alias-one, alias-two)" not in _block(rules)
        assert "A deliberately long description" in _block(rules)
        _set_limit(config_path, int(str(no_aliases["bytes"])) - 1)
        paths_only = _summary(sync.sync_hosts(config_path))
        assert paths_only["index"] == "paths_only", paths_only
        assert "A deliberately long description" not in _block(rules)
        assert "- areas/area-0.md\n" in _block(rules)
        print("compression ok (no_aliases, paths_only)")

        last_good = _block(rules)
        limit = sync.size_of(last_good) + 300
        _set_limit(config_path, limit)
        (root / "preferences.md").write_text(
            '---\ndescription: "preferences"\naliases: []\n---\n\n'
            + "".join(
                f"- [stated] Preference number {n} is long enough.\n" for n in range(80)
            ),
            encoding="utf-8",
        )
        over_result = sync.sync_hosts(config_path)
        over = _summary(over_result)
        assert over["index"] == "over_limit", over
        notice = over_result["hosts"]["claude-code"]["notice"]  # type: ignore[index]
        retained = _block(rules)
        assert sync.NOTICE_PREFIX in retained and "trim preferences.md" in retained
        assert "Preference number" not in retained
        assert sync.size_of(retained) <= limit
        assert "The previous block is kept." in str(notice)
        assert retained.replace(str(notice) + "\n\n", "", 1) == last_good
        stable = sync.sync_hosts(config_path)
        assert stable["status"] == "no_op", stable
        print("over-limit retention ok")

        removed = installer.uninstall(config_path, ["claude-code"])
        assert removed["status"] == "applied", removed
        assert rules.read_text(encoding="utf-8").rstrip() == "# Personal rules"
        print("uninstall ok")
    print("sync smoke ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
