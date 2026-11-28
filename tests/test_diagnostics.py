from __future__ import annotations

from pathlib import Path

import pytest

from keepygaga import host_adapters, installer, sync, watcher
from keepygaga.diagnostics import run_doctor
from keepygaga.host_common import HostSetupError
from tests.conftest import write_page


def _check(payload: dict[str, object], check_id: str) -> dict[str, object]:
    checks = payload["checks"]
    assert isinstance(checks, list)
    return next(check for check in checks if check["id"] == check_id)


def test_doctor_reports_unconfigured_and_uninitialized_root_as_warning(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    assert run_doctor(config)["status"] == "warning"

    config.write_text(
        f"[memory]\nroot = {str(tmp_path / 'missing')!r}\n", encoding="utf-8"
    )
    payload = run_doctor(config)

    assert payload["status"] == "warning"
    memory = _check(payload, "memory_tree")
    assert memory["details"]["source_status"] == "not_initialized"  # type: ignore[index]


def test_doctor_config_error_returns_error(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[memory\n", encoding="utf-8")

    assert run_doctor(config)["status"] == "error"


def test_doctor_is_ok_for_a_synced_install(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    installer.install(config, tmp_path / "memory", ["hermes"])

    payload = run_doctor(config)

    assert payload["status"] == "ok", payload
    assert _check(payload, "host_blocks")["details"] == {"hosts": {"hermes": "current"}}


def test_doctor_reports_format_issues_and_stale_blocks_without_blocking(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.toml"
    memory = tmp_path / "memory"
    installer.install(config, memory, ["hermes"])
    write_page(memory, "topics/new.md", "not a fact")

    payload = run_doctor(config)

    assert payload["status"] == "warning"
    tree = _check(payload, "memory_tree")
    assert "topics/new.md" in tree["details"]["pages"]  # type: ignore[index]
    blocks = _check(payload, "host_blocks")
    assert blocks["details"] == {"hosts": {"hermes": "stale"}}
    assert "keepygaga sync" in str(blocks["message"])


def test_doctor_reports_over_limit_block(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    memory = tmp_path / "memory"
    installer.install(config, memory, ["hermes"])
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "block_bytes = 8192", "block_bytes = 3000"
        ),
        encoding="utf-8",
    )
    write_page(memory, "preferences.md", *(f"- [stated] Rule {n}." for n in range(80)))

    block = _check(run_doctor(config), "block")

    assert block["status"] == "warning"
    assert "trim preferences.md" in str(block["message"])


def test_doctor_keeps_checking_hosts_after_one_host_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.toml"
    installer.install(config, tmp_path / "memory", ["hermes", "grok"])
    real = host_adapters.host_rules_path

    def broken(host: str) -> Path | None:
        if host == "grok":
            raise HostSetupError("grok home is a symlink")
        return real(host)

    monkeypatch.setattr(host_adapters, "host_rules_path", broken)

    payload = run_doctor(config)

    blocks = _check(payload, "host_blocks")["details"]
    assert blocks == {"hosts": {"hermes": "current", "grok": "conflict"}}
    if watcher.supported():
        details = _check(payload, "watcher")["details"]
        assert details["log"] == str(watcher.log_path())  # type: ignore[index]


def test_setup_sync_doctor_and_uninstall_follow_a_rules_symlink(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "shared.md"
    real.write_text("# Mine\n", encoding="utf-8")
    custom = home / ".claude_personal"
    custom.mkdir()
    link = custom / "CLAUDE.md"
    link.symlink_to(real)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom))
    config = tmp_path / "config.toml"
    memory = tmp_path / "memory"

    installer.install(config, memory, ["claude-code"])
    write_page(memory, "topics/tea.md", "- [stated] Oolong.")
    synced = sync.sync_hosts(config)

    assert link.is_symlink() and real.is_file() and not real.is_symlink()
    body = real.read_text(encoding="utf-8")
    assert body.startswith("# Mine\n") and "topics/tea.md" in body
    hosts = synced["hosts"]
    assert isinstance(hosts, dict)
    assert hosts["claude-code"]["status"] == "applied"  # type: ignore[index]
    assert _check(run_doctor(config), "host_blocks")["details"] == {
        "hosts": {"claude-code": "current"}
    }

    installer.uninstall(config, ["claude-code"])

    assert link.is_symlink()
    remaining = real.read_text(encoding="utf-8")
    assert remaining.startswith("# Mine\n")
    assert "Agent Contract" not in remaining


def test_install_refuses_dangling_and_directory_rules_symlinks(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = home / ".claude_personal"
    custom.mkdir()
    link = custom / "CLAUDE.md"
    link.symlink_to(tmp_path / "missing.md")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom))
    config = tmp_path / "config.toml"
    memory = tmp_path / "memory"

    with pytest.raises(HostSetupError, match="dangling symlink"):
        installer.install(config, memory, ["claude-code"])
    assert link.is_symlink() and not (tmp_path / "missing.md").exists()

    link.unlink()
    target = tmp_path / "rules-dir"
    target.mkdir()
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(HostSetupError, match="directory target"):
        installer.install(config, memory, ["claude-code"])
    assert link.is_symlink() and target.is_dir() and not any(target.iterdir())
