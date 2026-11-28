from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from keepygaga import host_adapters
from keepygaga.host_common import HostSetupError
from tests.conftest import config_for

OWNED = "keepygaga hook run {action} --owner=keepygaga-hook-v1 --host {host} --event E"


def _hook(command: str) -> dict[str, object]:
    return {"hooks": [{"type": "command", "command": command}]}


def _json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def test_claude_setup_cleans_legacy_grants_access_and_is_idempotent(
    home: Path, memory_root: Path, config_file: Path
) -> None:
    claude = home / ".claude"
    _write_json(
        home / ".claude.json",
        {
            "mcpServers": {"KeepyGaga": {"command": "keepygaga-mcp"}, "other": {}},
            "x": 1,
        },
    )
    _write_json(
        claude / "settings.json",
        {
            "theme": "dark",
            "permissions": {"allow": ["Bash(ls)"]},
            "hooks": {
                "SessionStart": [
                    _hook(OWNED.format(action="context", host="claude")),
                    _hook("other start"),
                ],
                "UserPromptSubmit": [
                    _hook(OWNED.format(action="route", host="claude"))
                ],
            },
        },
    )
    (claude / "CLAUDE.md").write_text("# Mine\n", encoding="utf-8")
    config = config_for(memory_root)

    first = host_adapters.setup_claude_code_host(config_file, config)
    second = host_adapters.setup_claude_code_host(config_file, config)

    assert first["status"] == "applied"
    assert second["status"] == "no_op", second
    assert _json(home / ".claude.json") == {"mcpServers": {"other": {}}, "x": 1}
    assert _json(claude / "settings.json") == {
        "theme": "dark",
        "permissions": {
            "allow": ["Bash(ls)"],
            "additionalDirectories": [str(memory_root)],
        },
        "hooks": {"SessionStart": [_hook("other start")]},
    }
    rules = (claude / "CLAUDE.md").read_text(encoding="utf-8")
    assert rules.startswith("# Mine\n") and "## Agent Contract" in rules
    assert host_adapters.host_wiring_current("claude-code", config_file, memory_root)
    assert host_adapters.host_rules_path("claude-code") == claude / "CLAUDE.md"


def test_claude_access_is_unchanged_when_a_parent_is_granted(
    home: Path, memory_root: Path, config_file: Path
) -> None:
    settings = home / ".claude" / "settings.json"
    granted = {"permissions": {"additionalDirectories": [str(memory_root.parent)]}}
    _write_json(settings, granted)
    original = settings.read_bytes()

    result = host_adapters.setup_claude_code_host(config_file, config_for(memory_root))

    assert result["settings"]["status"] == "no_op"  # type: ignore[index]
    assert settings.read_bytes() == original


def test_claude_uses_config_dir_for_mcp_and_rules(
    home: Path, memory_root: Path, config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = home / "custom-claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom))
    _write_json(custom / ".claude.json", {"mcpServers": {"keepygaga": {}}})
    _write_json(home / ".claude.json", {"mcpServers": {"keepygaga": {}}})

    host_adapters.setup_claude_code_host(config_file, config_for(memory_root))

    assert _json(custom / ".claude.json") == {"mcpServers": {}}
    assert _json(home / ".claude.json") == {"mcpServers": {"keepygaga": {}}}
    assert (custom / "CLAUDE.md").exists()


def test_workbuddy_removes_both_legacy_registrations_without_granting_access(
    home: Path, memory_root: Path, config_file: Path
) -> None:
    _write_json(home / ".workbuddy" / "mcp.json", {"mcpServers": {"keepygaga": {}}})
    _write_json(
        home / ".codebuddy" / ".mcp.json",
        {
            "mcpServers": {"keepygaga": {}, "kept": {}},
            "disabledMcpServers": ["keepygaga"],
        },
    )

    result = host_adapters.setup_workbuddy_host(config_file, config_for(memory_root))

    assert result["legacy_mcp"]["status"] == "applied"  # type: ignore[index]
    assert _json(home / ".codebuddy" / ".mcp.json") == {
        "mcpServers": {"kept": {}},
        "disabledMcpServers": [],
    }
    assert not (home / ".workbuddy" / "settings.json").exists()
    assert (home / ".workbuddy" / "CODEBUDDY.md").exists()


def test_antigravity_strips_bootstrap_target_and_keeps_other_hooks(
    home: Path, memory_root: Path, config_file: Path
) -> None:
    hooks = home / ".gemini" / "config" / "hooks.json"
    _write_json(
        hooks,
        {
            "shared-context-bootstrap": {
                "SessionStart": [
                    {
                        "type": "command",
                        "command": OWNED.format(action="context", host="agy_cli"),
                    }
                ],
                "PreInvocation": [{"type": "command", "command": "mine"}],
            }
        },
    )

    host_adapters.setup_antigravity_host(config_file, config_for(memory_root))

    assert _json(hooks) == {
        "shared-context-bootstrap": {
            "PreInvocation": [{"type": "command", "command": "mine"}]
        }
    }
    assert (home / ".gemini" / "AGENTS.md").exists()


def test_json_host_rejects_corrupt_rules_before_any_write(
    home: Path, memory_root: Path, config_file: Path
) -> None:
    mcp = home / ".claude.json"
    _write_json(mcp, {"mcpServers": {"keepygaga": {}}})
    original = mcp.read_bytes()
    rules = home / ".claude" / "CLAUDE.md"
    rules.parent.mkdir()
    rules.write_text("<!-- KEEPYGAGA:START -->\nno end\n", encoding="utf-8")

    with pytest.raises(HostSetupError):
        host_adapters.setup_claude_code_host(config_file, config_for(memory_root))

    assert mcp.read_bytes() == original


def test_json_host_follows_symlinked_rules_without_replacing_the_link(
    home: Path, memory_root: Path, config_file: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text("# Mine\n", encoding="utf-8")
    rules = home / ".claude" / "CLAUDE.md"
    rules.parent.mkdir()
    rules.symlink_to(elsewhere)
    config = config_for(memory_root)

    host_adapters.setup_claude_code_host(config_file, config)
    written = elsewhere.read_text(encoding="utf-8")
    host_adapters.uninstall_claude_code_host(config_file, config)

    assert rules.is_symlink()
    assert written.startswith("# Mine\n") and "## Agent Contract" in written
    assert "Agent Contract" not in elsewhere.read_text(encoding="utf-8")
    assert elsewhere.read_text(encoding="utf-8").startswith("# Mine\n")


def test_json_host_refuses_a_linked_config_subdirectory_before_any_write(
    home: Path, memory_root: Path, config_file: Path, tmp_path: Path
) -> None:
    gemini = home / ".gemini"
    gemini.mkdir()
    rules = gemini / "AGENTS.md"
    rules.write_text("mine\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    _write_json(elsewhere / "mcp_config.json", {"mcpServers": {"keepygaga": {}}})
    (gemini / "config").symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(HostSetupError, match="symlink parent"):
        host_adapters.setup_antigravity_host(config_file, config_for(memory_root))

    assert rules.read_text(encoding="utf-8") == "mine\n"
    assert _json(elsewhere / "mcp_config.json") == {"mcpServers": {"keepygaga": {}}}


def test_grok_follows_symlinked_rules_candidate(
    home: Path, memory_root: Path, config_file: Path, tmp_path: Path
) -> None:
    grok = home / ".grok"
    grok.mkdir()
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text("# Mine\n", encoding="utf-8")
    link = grok / "AGENTS.md"
    link.symlink_to(elsewhere)

    host_adapters.setup_grok_host(config_file, config_for(memory_root))

    assert link.is_symlink()
    text = elsewhere.read_text(encoding="utf-8")
    assert text.startswith("# Mine\n") and "## Agent Contract" in text


def test_grok_mention_outside_mcp_servers_is_not_a_registration(home: Path) -> None:
    grok = home / ".grok"
    grok.mkdir()
    (grok / "config.toml").write_text(
        '[notes]\ntext = "keepygaga was here"\n', encoding="utf-8"
    )

    assert not host_adapters._grok_config_mentions_keepygaga(grok)


def test_uninstall_skips_a_dangling_rules_symlink_and_still_removes_mcp(
    home: Path, memory_root: Path, config_file: Path, tmp_path: Path
) -> None:
    link = home / ".claude" / "CLAUDE.md"
    link.parent.mkdir()
    link.symlink_to(tmp_path / "missing.md")
    _write_json(home / ".claude.json", {"mcpServers": {"keepygaga": {}, "other": {}}})

    result = host_adapters.uninstall_claude_code_host(
        config_file, config_for(memory_root)
    )

    rules = result["rules"]
    assert isinstance(rules, dict)
    assert rules["status"] == "skipped"
    assert rules["reason"] == "rules file is a dangling symlink"
    assert link.is_symlink() and not (tmp_path / "missing.md").exists()
    assert _json(home / ".claude.json") == {"mcpServers": {"other": {}}}


def test_grok_uninstall_skips_a_dangling_rules_symlink(
    home: Path, memory_root: Path, config_file: Path, tmp_path: Path
) -> None:
    grok = home / ".grok"
    grok.mkdir()
    link = grok / "AGENTS.md"
    link.symlink_to(tmp_path / "missing.md")

    result = host_adapters.uninstall_grok_host(config_file, config_for(memory_root))

    rules = result["rules"]
    assert isinstance(rules, dict)
    assert rules["status"] == "skipped"
    assert rules["reason"] == "rules file is a dangling symlink"
    assert link.is_symlink() and not (tmp_path / "missing.md").exists()


def test_json_host_uninstall_removes_block_and_legacy_only(
    home: Path, memory_root: Path, config_file: Path
) -> None:
    config = config_for(memory_root)
    host_adapters.setup_claude_code_host(config_file, config)
    _write_json(home / ".claude.json", {"mcpServers": {"keepygaga": {}, "other": {}}})

    first = host_adapters.uninstall_claude_code_host(config_file, config)
    second = host_adapters.uninstall_claude_code_host(config_file, config)

    assert first["status"] == "applied" and second["status"] == "no_op"
    assert "KEEPYGAGA" not in (home / ".claude" / "CLAUDE.md").read_text(
        encoding="utf-8"
    )
    assert _json(home / ".claude.json") == {"mcpServers": {"other": {}}}


def test_hermes_removes_mcp_and_hooks_and_manages_soul(
    home: Path, memory_root: Path, config_file: Path
) -> None:
    hermes = home / ".hermes"
    hermes.mkdir()
    (hermes / "config.yaml").write_text(
        "# comment kept\n"
        "model: x\n"
        "mcp_servers:\n  keepygaga:\n    command: keepygaga-mcp\n  other:\n    command: o\n"
        "hooks:\n  # hooks comment kept\n  pre_llm_call:\n"
        f"  - command: {OWNED.format(action='context', host='hermes')}\n"
        "  - command: mine  # entry comment kept\n"
        "  post_llm_call:\n"
        f"  - command: {OWNED.format(action='closeout', host='hermes')}\n",
        encoding="utf-8",
    )
    config = config_for(memory_root)

    first = host_adapters.setup_hermes_host(config_file, config)
    second = host_adapters.setup_hermes_host(config_file, config)

    text = (hermes / "config.yaml").read_text(encoding="utf-8")
    assert first["status"] == "applied" and second["status"] == "no_op"
    assert "# comment kept" in text and "other:" in text and "mine" in text
    assert "# hooks comment kept" in text and "# entry comment kept" in text
    assert "post_llm_call" not in text
    assert "keepygaga" not in text
    assert "## Agent Contract" in (hermes / "SOUL.md").read_text(encoding="utf-8")


def test_grok_setup_skips_cli_without_legacy_registration(
    home: Path, memory_root: Path, config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grok = home / ".grok"
    _write_json(
        grok / "hooks" / "keepygaga.json",
        {"hooks": {"Stop": [_hook(OWNED.format(action="closeout", host="grok"))]}},
    )
    (grok / "AGENTS.md").write_text("mine\n", encoding="utf-8")
    monkeypatch.setattr(
        host_adapters, "_grok_binary", lambda _binary: pytest.fail("CLI used")
    )

    result = host_adapters.setup_grok_host(config_file, config_for(memory_root))

    assert result["hooks"]["status"] == "applied"  # type: ignore[index]
    assert _json(grok / "hooks" / "keepygaga.json") == {"hooks": {}}
    assert "## Agent Contract" in (grok / "AGENTS.md").read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="fake Grok CLI is a POSIX script")
def test_grok_removes_user_registration_through_cli(
    home: Path, memory_root: Path, config_file: Path, tmp_path: Path
) -> None:
    grok = home / ".grok"
    grok.mkdir()
    (grok / "config.toml").write_text(
        '[mcp_servers.KeepyGaga]\ncommand = "k"\n', encoding="utf-8"
    )
    state = tmp_path / "registered"
    state.touch()
    binary = tmp_path / "grok"
    binary.write_text(
        "#!/bin/sh\n"
        f'if [ "$2" = list ]; then if [ -f "{state}" ]; then '
        'echo \'[{"name":"keepygaga","scope":"user"}]\'; else echo \'[]\'; fi; '
        f'else rm -f "{state}"; fi\n',
        encoding="utf-8",
    )
    binary.chmod(0o755)

    result = host_adapters.setup_grok_host(
        config_file, config_for(memory_root), grok_binary=binary
    )

    assert result["mcp"]["status"] == "applied"  # type: ignore[index]
    assert not state.exists()
    assert list(grok.glob("config.toml.keepygaga-backup-*"))


def test_remove_hooks_strips_only_owned_commands_for_siblings(
    home: Path, config_file: Path
) -> None:
    settings = home / ".workbuddy" / "settings.json"
    _write_json(
        settings,
        {
            "hooks": {
                "SessionStart": [
                    _hook(OWNED.format(action="context", host="workbuddy")),
                    _hook("mine"),
                ]
            }
        },
    )

    result = host_adapters.remove_hooks("workbuddy", config_file)

    assert result["status"] == "applied"
    assert _json(settings) == {"hooks": {"SessionStart": [_hook("mine")]}}
    assert host_adapters.remove_hooks("hermes", config_file)["status"] == "no_op"


def test_host_rules_path_is_none_without_host_home(home: Path) -> None:
    assert host_adapters.host_rules_path("antigravity") is None
    (home / ".grok").mkdir()
    (home / ".grok" / "AGENTS.md").write_text("x", encoding="utf-8")
    assert host_adapters.host_rules_path("grok") == home / ".grok" / "AGENTS.md"
