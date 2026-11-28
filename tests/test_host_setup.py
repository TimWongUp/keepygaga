from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from keepygaga import host_setup
from keepygaga.host_common import (
    HostSetupError,
    HostSetupPartialError,
    merge_managed_contract,
    remove_managed_contract,
)
from keepygaga.version import CONTRACT_VERSION
from tests.conftest import config_for


def canonical() -> str:
    return (
        "<!-- KEEPYGAGA:START -->\n"
        f"<!-- KEEPYGAGA:CONTRACT:{CONTRACT_VERSION} -->\n"
        "# Contract\n"
        "<!-- KEEPYGAGA:END -->\n"
    )


def test_merge_appends_first_block_without_changing_existing_bytes() -> None:
    existing = "# Personal\r\nkeep this\r\n"

    merged = merge_managed_contract(existing, canonical(), source="AGENTS.md")

    assert merged.startswith(existing)
    assert merged == existing + "\n" + canonical()


def test_merge_replaces_block_in_place_and_preserves_outside_bytes() -> None:
    existing = (
        "before\r\n"
        "<!-- KEEPYGAGA:START -->\r\n"
        "<!-- KEEPYGAGA:VERSION:0.0.1 -->\r\n"
        "old\r\n"
        "<!-- KEEPYGAGA:END -->\r\n"
        "after\r\n"
    )

    merged = merge_managed_contract(existing, canonical(), source="AGENTS.md")

    assert merged == "before\r\n" + canonical() + "after\r\n"


def test_merge_replaces_exact_unmanaged_legacy_contract() -> None:
    legacy = "# Keepygaga Agent Contract\n\n- old rule\n"
    existing = f"before\n{legacy}after\n"

    merged = merge_managed_contract(
        existing, canonical(), source="AGENTS.md", legacy=legacy
    )

    assert merged == "before\n" + canonical() + "after\n"


def test_merge_refuses_modified_unmanaged_legacy_contract() -> None:
    with pytest.raises(HostSetupError, match="modified unmanaged legacy"):
        merge_managed_contract(
            "# Keepygaga Agent Contract\n\n- locally changed\n",
            canonical(),
            source="AGENTS.md",
            legacy="# Keepygaga Agent Contract\n\n- old rule\n",
        )


@pytest.mark.parametrize(
    "existing",
    [
        "<!-- KEEPYGAGA:START -->\nmissing end\n",
        "<!-- KEEPYGAGA:END -->\n",
        (
            "<!-- KEEPYGAGA:START -->\n"
            "<!-- KEEPYGAGA:END -->\n"
            "<!-- KEEPYGAGA:START -->\n"
            "<!-- KEEPYGAGA:END -->\n"
        ),
    ],
)
def test_merge_fails_closed_for_corrupt_or_duplicate_blocks(existing: str) -> None:
    with pytest.raises(HostSetupError):
        merge_managed_contract(existing, canonical(), source="AGENTS.md")


def test_remove_managed_contract_strips_block_and_preserves_outside_bytes() -> None:
    existing = "before\r\n" + canonical().replace("\n", "\r\n") + "after\r\n"

    removed = remove_managed_contract(existing, source="AGENTS.md")

    assert removed == "before\r\nafter\r\n"


def test_remove_managed_contract_is_noop_without_block() -> None:
    existing = "# Personal\nkeep this\n"

    assert remove_managed_contract(existing, source="AGENTS.md") == existing


def test_remove_managed_contract_strips_exact_unmanaged_legacy() -> None:
    legacy = "# Keepygaga Agent Contract\n\n- old rule\n"
    existing = f"before\n{legacy}after\n"

    removed = remove_managed_contract(existing, source="AGENTS.md", legacy=legacy)

    assert removed == "before\nafter\n"


def test_remove_managed_contract_refuses_modified_unmanaged_legacy() -> None:
    with pytest.raises(HostSetupError, match="modified unmanaged legacy"):
        remove_managed_contract(
            "# Keepygaga Agent Contract\n\n- locally changed\n",
            source="AGENTS.md",
            legacy="# Keepygaga Agent Contract\n\n- old rule\n",
        )


def test_remove_managed_contract_preserves_leading_blank_lines() -> None:
    existing = canonical() + "\nkept\n"

    removed = remove_managed_contract(existing, source="AGENTS.md")

    assert removed == "\nkept\n"


def test_remove_managed_contract_refuses_leftover_legacy_after_block() -> None:
    legacy = "# Keepygaga Agent Contract\n\n- old rule\n"
    existing = canonical() + legacy

    with pytest.raises(HostSetupError, match="still contains an unmanaged legacy"):
        remove_managed_contract(existing, source="AGENTS.md", legacy=legacy)


def test_codex_cli_discovery_prefers_newest_desktop_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_app_data = tmp_path / "LocalAppData"
    desktop_bin = local_app_data / "OpenAI" / "Codex" / "bin"
    older_desktop = desktop_bin / "older" / "codex.exe"
    current_desktop = desktop_bin / "current" / "codex.exe"
    path_codex = tmp_path / "npm" / "codex.cmd"
    for binary in (older_desktop, current_desktop, path_codex):
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.touch()
        binary.chmod(0o755)
    os.utime(older_desktop, (1, 1))
    os.utime(current_desktop, (2, 2))
    monkeypatch.delenv("CODEX_CLI_PATH", raising=False)
    monkeypatch.setattr(host_setup.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.setattr(
        host_setup.os, "get_exec_path", lambda: [str(path_codex.parent)]
    )
    monkeypatch.setattr(
        host_setup.shutil, "which", lambda *_args, **_kwargs: str(path_codex)
    )

    candidates = host_setup._codex_binary_candidates(None)

    assert candidates == (
        current_desktop.resolve(),
        older_desktop.resolve(),
        path_codex.resolve(),
    )
    assert host_setup._select_codex_binary(None) == current_desktop.resolve()


FAKE_CODEX = r"""
import os
import pathlib
import sys

home = pathlib.Path(os.environ["CODEX_HOME"])
state = home / "registered"
command = sys.argv[1:3]
if command == ["mcp", "get"]:
    if not state.exists():
        sys.exit("No MCP server named 'keepygaga'")
    print("{}")
elif command == ["mcp", "remove"]:
    state.unlink()
    config = home / "config.toml"
    text = config.read_text()
    start = text.index("[mcp_servers.keepygaga]")
    end = text.find("\n[", start + 1)
    config.write_text(text[:start] + (text[end + 1 :] if end != -1 else ""))
else:
    sys.exit(2)
"""


def _fake_codex(tmp_path: Path) -> Path:
    binary = tmp_path / "codex"
    binary.write_text(f"#!{sys.executable}\n{FAKE_CODEX}", encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    return binary


def _codex_home(tmp_path: Path) -> Path:
    home = tmp_path / ".codex"
    home.mkdir()
    return home


def test_rules_use_nonempty_override_and_refuse_stale_base_block(
    tmp_path: Path, memory_root: Path
) -> None:
    home = _codex_home(tmp_path)
    (home / "AGENTS.override.md").write_text("override\n", encoding="utf-8")
    rendering = host_setup.render_block(config_for(memory_root))

    result = host_setup.reconcile_codex_rules(home, rendering, root=memory_root)

    assert result["path"] == str(home / "AGENTS.override.md")
    assert "## Agent Contract" in (home / "AGENTS.override.md").read_text(
        encoding="utf-8"
    )
    (home / "AGENTS.md").write_text(canonical(), encoding="utf-8")
    with pytest.raises(HostSetupError, match="stale Keepygaga managed block"):
        host_setup.reconcile_codex_rules(home, rendering, root=memory_root)


def test_access_adds_memory_root_and_preserves_config(
    tmp_path: Path, memory_root: Path
) -> None:
    home = _codex_home(tmp_path)
    config = home / "config.toml"
    config.write_text(
        '# keep me\nmodel = "x"\n\n[sandbox_workspace_write]\n'
        'network_access = true\nwritable_roots = ["/elsewhere"]\n',
        encoding="utf-8",
    )

    plan = host_setup._prepare_codex_access(home, memory_root)
    host_setup._apply(plan)
    second = host_setup._prepare_codex_access(home, memory_root)

    text = config.read_text(encoding="utf-8")
    assert text.startswith('# keep me\nmodel = "x"\n')
    assert "network_access = true" in text
    import tomllib

    roots = tomllib.loads(text)["sandbox_workspace_write"]["writable_roots"]
    assert roots == ["/elsewhere", str(memory_root)]
    assert second.content is None


@pytest.mark.parametrize(
    "config",
    [
        'sandbox_mode = "danger-full-access"\n',
        '[sandbox_workspace_write]\nwritable_roots = ["{parent}"]\n',
    ],
)
def test_access_is_unchanged_when_codex_already_allows_writes(
    tmp_path: Path, memory_root: Path, config: str
) -> None:
    home = _codex_home(tmp_path)
    (home / "config.toml").write_text(
        config.format(parent=memory_root.parent.as_posix()), encoding="utf-8"
    )

    assert host_setup._prepare_codex_access(home, memory_root).content is None


def test_access_warns_when_the_codex_sandbox_is_read_only(
    tmp_path: Path, memory_root: Path
) -> None:
    home = _codex_home(tmp_path)
    config = home / "config.toml"
    config.write_text('sandbox_mode = "read-only"\n', encoding="utf-8")

    first = host_setup._codex_access(home, memory_root)
    second = host_setup._codex_access(home, memory_root)

    assert first["status"] == "warning" and first["written"] is True
    assert second["status"] == "warning" and second["written"] is False
    assert "read-only" in str(first["message"])
    import tomllib

    parsed = tomllib.loads(config.read_text(encoding="utf-8"))
    assert parsed["sandbox_mode"] == "read-only"
    assert parsed["sandbox_workspace_write"]["writable_roots"] == [str(memory_root)]
    assert host_setup._overall({"access": first, "rules": {"status": "applied"}}) == (
        "warning"
    )


def test_read_only_write_then_failure_is_a_partial_commit(
    tmp_path: Path,
    memory_root: Path,
    config_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _codex_home(tmp_path)
    (home / "config.toml").write_text('sandbox_mode = "read-only"\n', encoding="utf-8")

    def fail(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise HostSetupError("rules write failed")

    monkeypatch.setattr(host_setup, "reconcile_codex_rules", fail)

    with pytest.raises(HostSetupPartialError) as raised:
        host_setup.setup_codex_host(
            config_file, config_for(memory_root), codex_home=home
        )

    access = raised.value.components["access"]
    assert access["status"] == "warning" and access["written"] is True  # type: ignore[index]


@pytest.mark.skipif(os.name == "nt", reason="shell-script fake Codex is POSIX-only")
def test_setup_removes_legacy_wiring_and_is_idempotent(
    tmp_path: Path, memory_root: Path, config_file: Path
) -> None:
    home = _codex_home(tmp_path)
    (home / "registered").touch()
    (home / "config.toml").write_text(
        '[mcp_servers.keepygaga]\ncommand = "keepygaga-mcp"\n\n'
        '[mcp_servers.other]\ncommand = "other"\n',
        encoding="utf-8",
    )
    (home / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "keepygaga hook run context --owner=keepygaga-hook-v1 --host codex --event SessionStart",
                                }
                            ]
                        },
                        {"hooks": [{"type": "command", "command": "other-tool start"}]},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    binary = _fake_codex(tmp_path)
    config = config_for(memory_root)

    first = host_setup.setup_codex_host(
        config_file, config, codex_home=home, codex_binary=binary
    )
    second = host_setup.setup_codex_host(
        config_file, config, codex_home=home, codex_binary=binary
    )

    assert first["status"] == "applied"
    assert first["mcp"]["status"] == "applied"  # type: ignore[index]
    assert second["status"] == "no_op", second
    hooks = json.loads((home / "hooks.json").read_text(encoding="utf-8"))
    assert hooks == {
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": "other-tool start"}]}
            ]
        }
    }
    text = (home / "config.toml").read_text(encoding="utf-8")
    assert "[mcp_servers.other]" in text and "keepygaga]" not in text
    assert str(memory_root) in text
    assert "## Agent Contract" in (home / "AGENTS.md").read_text(encoding="utf-8")


def test_setup_without_legacy_mcp_does_not_need_codex_cli(
    tmp_path: Path,
    memory_root: Path,
    config_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _codex_home(tmp_path)
    monkeypatch.setattr(
        host_setup, "_select_codex_binary", lambda _binary: pytest.fail("CLI used")
    )

    result = host_setup.setup_codex_host(
        config_file, config_for(memory_root), codex_home=home
    )

    assert result["mcp"]["status"] == "no_op"  # type: ignore[index]


def test_uninstall_removes_block_and_is_idempotent(
    tmp_path: Path, memory_root: Path, config_file: Path
) -> None:
    home = _codex_home(tmp_path)
    (home / "AGENTS.md").write_text("mine\n", encoding="utf-8")
    config = config_for(memory_root)
    host_setup.setup_codex_host(config_file, config, codex_home=home)

    first = host_setup.uninstall_codex_host(config_file, config, codex_home=home)
    second = host_setup.uninstall_codex_host(config_file, config, codex_home=home)

    assert first["rules"]["status"] == "applied"  # type: ignore[index]
    assert second["status"] == "no_op"
    assert (home / "AGENTS.md").read_text(encoding="utf-8").rstrip() == "mine"


@pytest.mark.skipif(os.name == "nt", reason="shell-script fake Codex is POSIX-only")
def test_symlinked_codex_rules_setup_and_uninstall_keep_the_link(
    tmp_path: Path, memory_root: Path, config_file: Path
) -> None:
    home = _codex_home(tmp_path)
    real = tmp_path / "shared.md"
    real.write_text("# Mine\n", encoding="utf-8")
    link = home / "AGENTS.md"
    link.symlink_to(real)
    binary = _fake_codex(tmp_path)
    config = config_for(memory_root)

    host_setup.setup_codex_host(
        config_file, config, codex_home=home, codex_binary=binary
    )
    (home / "registered").touch()
    (home / "config.toml").write_text(
        '[mcp_servers.keepygaga]\ncommand = "keepygaga-mcp"\n\n'
        '[mcp_servers.other]\ncommand = "other"\n',
        encoding="utf-8",
    )
    removed = host_setup.uninstall_codex_host(
        config_file, config, codex_home=home, codex_binary=binary
    )

    written = real.read_text(encoding="utf-8")
    config_text = (home / "config.toml").read_text(encoding="utf-8")
    assert link.is_symlink() and real.is_file() and not real.is_symlink()
    assert written.startswith("# Mine\n") and "Agent Contract" not in written
    assert removed["rules"]["status"] == "applied"  # type: ignore[index]
    assert removed["mcp"]["status"] == "applied"  # type: ignore[index]
    assert "[mcp_servers.other]" in config_text and "keepygaga]" not in config_text


@pytest.mark.skipif(os.name == "nt", reason="shell-script fake Codex is POSIX-only")
def test_uninstall_skips_dangling_codex_rules_and_still_removes_mcp(
    tmp_path: Path, memory_root: Path, config_file: Path
) -> None:
    home = _codex_home(tmp_path)
    (home / "registered").touch()
    (home / "config.toml").write_text(
        '[mcp_servers.keepygaga]\ncommand = "keepygaga-mcp"\n\n'
        '[mcp_servers.other]\ncommand = "other"\n',
        encoding="utf-8",
    )
    link = home / "AGENTS.md"
    link.symlink_to(tmp_path / "missing.md")
    binary = _fake_codex(tmp_path)

    removed = host_setup.uninstall_codex_host(
        config_file,
        config_for(memory_root),
        codex_home=home,
        codex_binary=binary,
    )

    rules = removed["rules"]
    config_text = (home / "config.toml").read_text(encoding="utf-8")
    assert isinstance(rules, dict)
    assert rules["status"] == "skipped"
    assert rules["reason"] == "rules file is a dangling symlink"
    assert link.is_symlink() and not (tmp_path / "missing.md").exists()
    assert removed["mcp"]["status"] == "applied"  # type: ignore[index]
    assert "[mcp_servers.other]" in config_text and "keepygaga]" not in config_text
