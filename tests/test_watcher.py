from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from keepygaga import installer, watcher
from keepygaga.host_common import HostSetupError


class FakeLaunchd:
    """launchctl stand-in; each command in `failing` fails once.

    `unload_lag` keeps the service visible to that many `print` calls after a
    bootout, and bootstrap fails while the service is still loaded, as launchd does.
    """

    def __init__(self) -> None:
        self.loaded = False
        self.failing: list[str] = []
        self.unload_lag = 0
        self._pending_unload = 0

    def __call__(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        command = arguments[0]
        code = 0
        if command in self.failing:
            self.failing.remove(command)
            code = 5
        elif command == "bootstrap":
            code = 37 if self._visible() else 0
            self.loaded = code == 0
        elif command == "bootout":
            self.loaded = False
            self._pending_unload = self.unload_lag
        elif command == "print":
            code = 0 if self._visible() else 113
            self._pending_unload = max(0, self._pending_unload - 1)
        return subprocess.CompletedProcess(["launchctl", *arguments], code, "", "no")

    def _visible(self) -> bool:
        return self.loaded or self._pending_unload > 0


@pytest.fixture
def launchd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeLaunchd:
    fake = FakeLaunchd()
    launcher = tmp_path / "bin" / "keepygaga"
    monkeypatch.setattr(watcher, "_launchctl", fake)
    monkeypatch.setattr(watcher, "supported", lambda: True)
    monkeypatch.setattr(watcher, "_domain", lambda: "gui/501")
    monkeypatch.setattr(watcher, "resolve_launcher", lambda _name: launcher)
    monkeypatch.setattr(watcher, "UNLOAD_POLL_SECONDS", 0)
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
    assert not watcher.log_path().parent.exists()
    assert not watcher.plist_path().parent.exists()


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


def test_reload_waits_until_bootout_has_finished(
    launchd: FakeLaunchd, tmp_path: Path
) -> None:
    config = tmp_path / "config.toml"
    watcher.install(config, tmp_path / "memory")
    launchd.unload_lag = 3

    assert watcher.install(config, tmp_path / "other")["status"] == "applied"
    assert watcher.status(config, tmp_path / "other") == "current"


def test_reload_that_never_unloads_reports_an_unknown_state(
    launchd: FakeLaunchd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, root = tmp_path / "config.toml", tmp_path / "memory"
    watcher.install(config, root)
    previous = watcher.plist_path().read_bytes()
    monkeypatch.setattr(watcher, "UNLOAD_TIMEOUT_SECONDS", 0)
    launchd.unload_lag = 10**6

    with pytest.raises(HostSetupError, match="still loaded") as raised:
        watcher.install(config, tmp_path / "other")

    assert "run keepygaga repair" in str(raised.value)
    assert "restored" not in str(raised.value)
    assert watcher.plist_path().read_bytes() == previous


def test_refused_bootout_keeps_the_old_service_without_waiting(
    launchd: FakeLaunchd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, root = tmp_path / "config.toml", tmp_path / "memory"
    watcher.install(config, root)
    monkeypatch.setattr(watcher, "_wait_unloaded", lambda: pytest.fail("waited"))
    launchd.failing = ["bootout"]

    with pytest.raises(HostSetupError, match="restored the previous"):
        watcher.install(config, tmp_path / "other")

    assert watcher.status(config, root) == "current"


def test_unexpected_print_exit_is_not_treated_as_unloaded(
    launchd: FakeLaunchd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*arguments: str) -> subprocess.CompletedProcess[str]:
        code = 5 if arguments[0] == "print" else 0
        return subprocess.CompletedProcess(["launchctl", *arguments], code, "", "")

    monkeypatch.setattr(watcher, "_launchctl", broken)

    with pytest.raises(HostSetupError, match="state is unknown"):
        watcher.install(tmp_path / "config.toml", tmp_path)
    assert not watcher.plist_path().exists()


def test_symlinked_plist_is_refused_before_any_directory_is_made(
    launchd: FakeLaunchd, tmp_path: Path
) -> None:
    agents = watcher.plist_path().parent
    agents.mkdir(parents=True)
    watcher.plist_path().symlink_to(tmp_path / "elsewhere.plist")

    with pytest.raises(HostSetupError, match="symlink"):
        watcher.install(tmp_path / "config.toml", tmp_path)

    assert not watcher.log_path().parent.exists()


def test_log_path_must_not_be_a_symlink(launchd: FakeLaunchd, tmp_path: Path) -> None:
    log = watcher.log_path()
    log.parent.mkdir(parents=True)
    log.symlink_to(tmp_path / "elsewhere.log")

    with pytest.raises(HostSetupError, match="symlink"):
        watcher.install(tmp_path / "config.toml", tmp_path)

    assert not watcher.plist_path().exists()
