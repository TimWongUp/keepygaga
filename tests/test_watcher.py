from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from keepygaga import installer, watcher
from keepygaga.host_common import HostSetupError


class FakeLaunchd:
    """launchctl stand-in; each command in `failing` fails once."""

    def __init__(self) -> None:
        self.loaded = False
        self.failing: list[str] = []

    def __call__(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        command = arguments[0]
        code = 0
        if command in self.failing:
            self.failing.remove(command)
            code = 5
        elif command == "bootstrap":
            self.loaded = True
        elif command == "bootout":
            self.loaded = False
        elif command == "print":
            code = 0 if self.loaded else 113
        return subprocess.CompletedProcess(["launchctl", *arguments], code, "", "no")


@pytest.fixture
def launchd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeLaunchd:
    fake = FakeLaunchd()
    launcher = tmp_path / "bin" / "keepygaga"
    monkeypatch.setattr(watcher, "_launchctl", fake)
    monkeypatch.setattr(watcher, "supported", lambda: True)
    monkeypatch.setattr(watcher, "_domain", lambda: "gui/501")
    monkeypatch.setattr(watcher, "resolve_launcher", lambda _name: launcher)
    return fake


def test_install_logs_stderr_and_reports_loaded_state(
    launchd: FakeLaunchd, tmp_path: Path
) -> None:
    config, root = tmp_path / "config.toml", tmp_path / "memory"

    assert watcher.status(config, root) == "missing"
    assert watcher.install(config, root)["status"] == "applied"
    assert watcher.status(config, root) == "current"
    assert watcher.install(config, root)["status"] == "no_op"
    assert watcher.log_path().parent.is_dir()
    assert str(watcher.log_path()).encode() in watcher.plist_path().read_bytes()

    launchd.loaded = False
    assert watcher.status(config, root) == "not_loaded"


def test_status_reports_an_unresolvable_launcher(
    launchd: FakeLaunchd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(_name: str) -> Path:
        raise RuntimeError("keepygaga launcher was not found")

    monkeypatch.setattr(watcher, "resolve_launcher", missing)

    assert watcher.status(tmp_path / "c.toml", tmp_path) == "launcher_unavailable"


def test_failed_reload_restores_the_previous_service(
    launchd: FakeLaunchd, tmp_path: Path
) -> None:
    config, root = tmp_path / "config.toml", tmp_path / "memory"
    watcher.install(config, root)
    previous = watcher.plist_path().read_bytes()
    launchd.failing = ["bootstrap"]

    with pytest.raises(HostSetupError, match="restored the previous"):
        watcher.install(config, tmp_path / "other-root")

    assert watcher.plist_path().read_bytes() == previous
    assert watcher.status(config, root) == "current"


def test_failed_first_load_removes_the_new_plist(
    launchd: FakeLaunchd, tmp_path: Path
) -> None:
    launchd.failing = ["bootstrap"]

    with pytest.raises(HostSetupError, match="removed the new plist"):
        watcher.install(tmp_path / "config.toml", tmp_path)

    assert not watcher.plist_path().exists()


def test_uninstall_keeps_the_plist_when_bootout_fails(
    launchd: FakeLaunchd, tmp_path: Path, memory_root: Path
) -> None:
    config = tmp_path / "config.toml"
    installer.install(config, memory_root, ["hermes"])
    launchd.failing = ["bootout"]

    result = installer.uninstall(config, ["hermes"])

    assert result["status"] == "partial_commit"
    assert result["watcher"]["status"] == "error"  # type: ignore[index]
    assert watcher.plist_path().exists()
