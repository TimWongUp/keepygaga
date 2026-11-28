"""Per-user macOS LaunchAgent that runs `keepygaga sync` when Memory Root changes.

launchd `WatchPaths` watches each listed directory with a vnode kqueue: it fires when
a directory entry is added, removed, or renamed (new files and atomic replacement), but
not when an existing file is rewritten in place, which is how most editors and Agent
file tools save. `StartInterval` therefore re-runs the idempotent sync as a fallback.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from keepygaga.host_common import HostSetupError, atomic_write, json_result
from keepygaga.launchers import resolve_launcher
from keepygaga.paths import DYNAMIC_DIRS

LABEL = "io.github.timwongup.keepygaga.sync"
FALLBACK_INTERVAL_SECONDS = 300


def supported() -> bool:
    return sys.platform == "darwin"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def plist_bytes(config_path: Path, root: Path, launcher: Path) -> bytes:
    payload = {
        "Label": LABEL,
        "ProgramArguments": [
            str(launcher),
            "--config",
            str(config_path.resolve()),
            "sync",
        ],
        "WatchPaths": [str(root), *(str(root / scope) for scope in DYNAMIC_DIRS)],
        "StartInterval": FALLBACK_INTERVAL_SECONDS,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "StandardOutPath": os.devnull,
        "StandardErrorPath": os.devnull,
    }
    return plistlib.dumps(payload, sort_keys=False)


def _launchctl(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", *arguments],
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )


def _domain() -> str:
    return f"gui/{os.getuid()}"


def install(config_path: Path, root: Path) -> dict[str, object]:
    if not supported():
        return json_result("skipped", reason="the background watcher is macOS-only")
    path = plist_path()
    try:
        launcher = resolve_launcher("keepygaga")
    except RuntimeError as exc:
        raise HostSetupError(str(exc)) from exc
    content = plist_bytes(config_path, root, launcher)
    status, _backup = atomic_write(path, content, backup=False)
    loaded = _launchctl("print", f"{_domain()}/{LABEL}").returncode == 0
    if status == "applied" or not loaded:
        if loaded:
            _launchctl("bootout", f"{_domain()}/{LABEL}")
        started = _launchctl("bootstrap", _domain(), str(path))
        if started.returncode != 0:
            raise HostSetupError(
                f"LaunchAgent could not be loaded: {started.stderr.strip()}"
            )
        status = "applied"
    return json_result(status, path=str(path), label=LABEL)


def uninstall() -> dict[str, object]:
    if not supported():
        return json_result("skipped", reason="the background watcher is macOS-only")
    path = plist_path()
    loaded = _launchctl("print", f"{_domain()}/{LABEL}").returncode == 0
    if loaded:
        _launchctl("bootout", f"{_domain()}/{LABEL}")
    existed = path.exists()
    if existed:
        path.unlink()
    return json_result(
        "applied" if loaded or existed else "no_op", path=str(path), label=LABEL
    )


def status(config_path: Path, root: Path) -> str:
    if not supported():
        return "unsupported"
    path = plist_path()
    try:
        current = path.read_bytes()
        expected = plist_bytes(config_path, root, resolve_launcher("keepygaga"))
    except (OSError, RuntimeError):
        return "missing"
    return "current" if current == expected else "stale"
