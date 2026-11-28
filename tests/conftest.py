from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from keepygaga import config, watcher
from keepygaga.config import KeepygagaConfig, MemoryFilesConfig, MemoryLimitsConfig
from keepygaga.memory_init import initialize_memory_tree


def write_page(
    root: Path,
    path: str,
    *facts: str,
    description: str = "desc",
    aliases: tuple[str, ...] = (),
) -> Path:
    quoted = ", ".join(f'"{alias}"' for alias in aliases)
    body = "".join(f"{fact}\n" for fact in facts)
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f'---\ndescription: "{description}"\naliases: [{quoted}]\n---\n\n{body}',
        encoding="utf-8",
    )
    return target


def config_for(root: Path, *, block_bytes: int = 8192) -> KeepygagaConfig:
    return KeepygagaConfig(
        memory=MemoryFilesConfig(
            root=str(root), limits=MemoryLimitsConfig(block_bytes=block_bytes)
        )
    )


@pytest.fixture
def memory_root(tmp_path: Path) -> Path:
    root = tmp_path / "agents-memory"
    assert initialize_memory_tree(root)["status"] == "applied"
    return root


@pytest.fixture
def config_file(tmp_path: Path, memory_root: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(f"[memory]\nroot = {str(memory_root)!r}\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test runs in a temporary user home and never runs launchctl.

    Install and sync write every recorded host's global rules and load a LaunchAgent,
    so no test may see the real home directory.
    """
    selected = tmp_path / "home"
    selected.mkdir()
    for variable in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(variable, str(selected))
    for variable in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(variable, str(selected / variable.lower()))
    for variable in (
        "CLAUDE_CONFIG_DIR",
        "CODEX_HOME",
        "KEEPYGAGA_CONFIG",
        "CODEX_CLI_PATH",
    ):
        monkeypatch.delenv(variable, raising=False)
    loaded: set[str] = set()

    def fake_launchctl(*arguments: str) -> subprocess.CompletedProcess[str]:
        command = arguments[0]
        if command == "bootstrap":
            loaded.add(watcher.LABEL)
        elif command == "bootout":
            loaded.discard(watcher.LABEL)
        code = 113 if command == "print" and watcher.LABEL not in loaded else 0
        return subprocess.CompletedProcess(["launchctl", *arguments], code, "", "")

    monkeypatch.setattr(watcher, "_launchctl", fake_launchctl)
    monkeypatch.setattr(config, "DEFAULT_CONFIG_PATH", selected / "default-config.toml")
    return selected
