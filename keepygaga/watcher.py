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
import time
from pathlib import Path

from keepygaga.host_common import (
    HostSetupError,
    atomic_write,
    ensure_regular_target,
    ensure_safe_parent,
    json_result,
)
from keepygaga.launchers import resolve_launcher
from keepygaga.paths import DYNAMIC_DIRS

LABEL = "io.github.timwongup.keepygaga.sync"
FALLBACK_INTERVAL_SECONDS = 300
# `launchctl bootout` can return before launchd has removed the service.
UNLOAD_TIMEOUT_SECONDS = 10.0
UNLOAD_POLL_SECONDS = 0.1


def supported() -> bool:
    return sys.platform == "darwin"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def log_path() -> Path:
    """Where launchd appends sync's stderr; it is never rotated."""
    return Path.home() / "Library" / "Application Support" / "Keepygaga" / "sync.log"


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
        "StandardErrorPath": str(log_path()),
    }
    return plistlib.dumps(payload, sort_keys=False)


def _launchctl(*arguments: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["launchctl", *arguments],
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HostSetupError(f"launchctl could not be run: {exc}") from exc


def _domain() -> str:
    if sys.platform == "win32":
        raise HostSetupError("launchd is macOS-only")
    return f"gui/{os.getuid()}"


def _loaded() -> bool:
    return _launchctl("print", f"{_domain()}/{LABEL}").returncode == 0


def _run(action: str, *arguments: str) -> None:
    result = _launchctl(action, *arguments)
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit {result.returncode}"
        raise HostSetupError(f"launchctl {action} failed: {detail}")


def _unloaded() -> bool:
    """Wait up to UNLOAD_TIMEOUT_SECONDS for launchd to drop the service."""
    deadline = time.monotonic() + UNLOAD_TIMEOUT_SECONDS
    while _loaded():
        if time.monotonic() >= deadline:
            return False
        time.sleep(UNLOAD_POLL_SECONDS)
    return True


def _bootout() -> None:
    _run("bootout", f"{_domain()}/{LABEL}")
    if not _unloaded():
        raise HostSetupError(
            f"LaunchAgent was still loaded {UNLOAD_TIMEOUT_SECONDS:g}s after bootout"
        )


def _prepare_log() -> list[Path]:
    """Create the log directory; return the directories this call created."""
    log = log_path()
    ensure_safe_parent(log)
    ensure_regular_target(log)
    missing = [parent for parent in log.parents if not parent.exists()]
    log.parent.mkdir(parents=True, exist_ok=True)
    return missing


def _remove_dirs(created: list[Path]) -> None:
    """Remove directories this install created, deepest first, if still empty."""
    for directory in sorted(
        set(created), key=lambda item: len(item.parts), reverse=True
    ):
        try:
            directory.rmdir()
        except OSError:
            continue


def _restore(path: Path, previous: bytes | None, *, was_loaded: bool) -> str:
    """Put the previous plist and service back after a failed reload."""
    try:
        if previous is None:
            path.unlink(missing_ok=True)
            return "removed the new plist"
        atomic_write(path, previous, backup=False)
        if was_loaded and _unloaded():
            _run("bootstrap", _domain(), str(path))
        return "restored the previous LaunchAgent"
    except (HostSetupError, OSError) as exc:
        return f"could not restore the previous LaunchAgent: {exc}"


def install(config_path: Path, root: Path) -> dict[str, object]:
    if not supported():
        return json_result("skipped", reason="the background watcher is macOS-only")
    path = plist_path()
    try:
        launcher = resolve_launcher("keepygaga")
    except RuntimeError as exc:
        raise HostSetupError(str(exc)) from exc
    content = plist_bytes(config_path, root, launcher)
    previous = path.read_bytes() if path.is_file() else None
    plist_dirs = [parent for parent in path.parents if not parent.exists()]
    created = _prepare_log() + plist_dirs
    status, _backup = atomic_write(path, content, backup=False)
    loaded = _loaded()
    if status == "no_op" and loaded:
        return json_result("no_op", path=str(path), label=LABEL, log=str(log_path()))
    try:
        if loaded:
            _bootout()
        _run("bootstrap", _domain(), str(path))
    except HostSetupError as exc:
        restored = _restore(path, previous, was_loaded=loaded)
        if previous is None:
            _remove_dirs(created)
        raise HostSetupError(
            f"LaunchAgent could not be loaded: {exc}; {restored}"
        ) from exc
    return json_result("applied", path=str(path), label=LABEL, log=str(log_path()))


def uninstall() -> dict[str, object]:
    if not supported():
        return json_result("skipped", reason="the background watcher is macOS-only")
    path = plist_path()
    loaded = _loaded()
    if loaded:
        # Keep the plist when launchd still runs it, so a retry can unload it.
        _bootout()
    existed = path.exists()
    if existed:
        path.unlink()
    return json_result(
        "applied" if loaded or existed else "no_op", path=str(path), label=LABEL
    )


def status(config_path: Path, root: Path) -> str:
    """current, stale, missing, not_loaded, launcher_unavailable, or unsupported."""
    if not supported():
        return "unsupported"
    try:
        expected = plist_bytes(config_path, root, resolve_launcher("keepygaga"))
    except RuntimeError:
        return "launcher_unavailable"
    try:
        current = plist_path().read_bytes()
    except OSError:
        return "missing"
    if current != expected:
        return "stale"
    try:
        return "current" if _loaded() else "not_loaded"
    except HostSetupError:
        return "not_loaded"
