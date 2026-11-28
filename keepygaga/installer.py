"""Standalone product installation, observation, repair, upgrade, and removal."""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

from keepygaga import __version__, watcher
from keepygaga.config import (
    KeepygagaConfig,
    MemoryLimitsConfig,
    load_config,
)
from keepygaga.diagnostics import run_doctor
from keepygaga.host_common import (
    HostSetupError,
    HostSetupPartialError,
    atomic_write,
)
from keepygaga.memory_init import initialize_memory_tree
from keepygaga.version import CONTRACT_VERSION, INSTALLER_SCHEMA_VERSION

SUPPORTED_HOSTS = (
    "codex",
    "claude-code",
    "workbuddy",
    "grok",
    "hermes",
    "antigravity",
)

_RELEASE_VERSION_RE = re.compile(
    r"v?(?P<major>0|[1-9][0-9]*)\."
    r"(?P<minor>0|[1-9][0-9]*)\."
    r"(?P<patch>0|[1-9][0-9]*)"
)

_HOST_CALLS = {
    "codex": ("keepygaga.host_setup", "setup_codex_host", "uninstall_codex_host"),
    "claude-code": (
        "keepygaga.host_adapters",
        "setup_claude_code_host",
        "uninstall_claude_code_host",
    ),
    "workbuddy": (
        "keepygaga.host_adapters",
        "setup_workbuddy_host",
        "uninstall_workbuddy_host",
    ),
    "grok": ("keepygaga.host_adapters", "setup_grok_host", "uninstall_grok_host"),
    "hermes": (
        "keepygaga.host_adapters",
        "setup_hermes_host",
        "uninstall_hermes_host",
    ),
    "antigravity": (
        "keepygaga.host_adapters",
        "setup_antigravity_host",
        "uninstall_antigravity_host",
    ),
}


def config_directory() -> Path:
    if os.name == "nt":
        raw = os.environ.get("APPDATA", "").strip()
        if not raw:
            raise HostSetupError("APPDATA is required to locate Keepygaga config")
        return Path(raw).expanduser().resolve() / "Keepygaga"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Keepygaga"
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (
        Path(raw).expanduser().resolve() / "keepygaga"
        if raw
        else Path.home() / ".config" / "keepygaga"
    )


def default_config_path() -> Path:
    return config_directory() / "config.toml"


def default_memory_root() -> Path:
    if os.name == "nt" or sys.platform == "darwin":
        return config_directory() / "agents-memory"
    raw = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(raw).expanduser().resolve() if raw else Path.home() / ".local" / "share"
    return base / "keepygaga" / "agents-memory"


_STATE_FILE_NAME = "install-state.json"


def state_path(config_path: Path | None = None) -> Path:
    if config_path is None:
        return config_directory() / _STATE_FILE_NAME
    resolved = config_path.expanduser().resolve()
    if resolved.name == default_config_path().name:
        return resolved.parent / _STATE_FILE_NAME
    return resolved.parent / f"install-state.{resolved.name}.json"


@contextmanager
def _state_guard(config_path: Path) -> Iterator[None]:
    lock_path = state_path(config_path).with_suffix(".lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(lock_path), timeout=30):
            yield
    except Timeout as exc:
        raise HostSetupError(
            f"timed out waiting for Keepygaga install state: {lock_path}"
        ) from exc


def _config_bytes(memory_root: Path) -> bytes:
    escaped = str(memory_root.resolve()).replace("\\", "\\\\").replace('"', '\\"')
    limits = MemoryLimitsConfig()
    return (
        f'[memory]\nroot = "{escaped}"\n\n'
        "[memory.limits]\n"
        "# Maximum UTF-8 size of the managed block that sync writes into global rules.\n"
        f"block_bytes = {limits.block_bytes}\n"
    ).encode()


def ensure_config(config_path: Path, memory_root: Path) -> dict[str, object]:
    try:
        existing = config_path.read_bytes() if config_path.exists() else None
    except OSError as exc:
        raise HostSetupError(
            f"Keepygaga config could not be read: {config_path}"
        ) from exc
    if existing is not None:
        configured = load_config(config_path)
        if configured.memory.root.strip():
            live_root = Path(configured.memory.root).expanduser().resolve()
            if live_root != memory_root.resolve():
                raise HostSetupError(
                    f"configured memory root {live_root} differs from requested {memory_root.resolve()}"
                )
            return {"status": "no_op", "path": str(config_path)}
        if existing.strip():
            raise HostSetupError(
                "existing config does not define memory.root; update it explicitly "
                f"instead of allowing install to overwrite {config_path}"
            )
    try:
        status, backup = atomic_write(
            config_path,
            _config_bytes(memory_root),
            expected_original=existing,
        )
    except HostSetupError:
        raise
    except OSError as exc:
        raise HostSetupError(
            f"Keepygaga config could not be written: {config_path}"
        ) from exc
    return {"status": status, "path": str(config_path), "backup": backup}


def _read_state_snapshot(
    config_path: Path, *, for_write: bool = False
) -> tuple[dict[str, Any], bytes | None]:
    path = state_path(config_path)
    value, original = _read_state_file(path)
    if not _state_belongs_to(value, config_path):
        if for_write:
            raise HostSetupError(
                f"install state belongs to another config: {path}; migrate the "
                "recorded config state to its config-specific path before installing this config"
            )
        value = {}
    legacy = path.with_name(_STATE_FILE_NAME)
    if original is None and legacy != path:
        try:
            legacy_value, _ = _read_state_file(legacy)
        except HostSetupError:
            legacy_value = {}
        if legacy_value.get("config_path") == str(config_path.resolve()):
            value = legacy_value
    return value, original


def _state_belongs_to(value: Mapping[str, Any], config_path: Path) -> bool:
    recorded = value.get("config_path")
    return recorded is None or recorded == str(config_path.resolve())


def _read_state_file(path: Path) -> tuple[dict[str, Any], bytes | None]:
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        return {}, None
    except OSError as exc:
        raise HostSetupError(f"Keepygaga install state is invalid: {path}") from exc
    try:
        value = json.loads(original)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise HostSetupError(f"Keepygaga install state is invalid: {path}") from exc
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != INSTALLER_SCHEMA_VERSION
    ):
        raise HostSetupError(
            f"Keepygaga install state has an unsupported schema: {path}"
        )
    hosts = value.get("hosts")
    if not isinstance(hosts, dict) or any(
        host not in SUPPORTED_HOSTS or not isinstance(host_state, dict)
        for host, host_state in hosts.items()
    ):
        raise HostSetupError(f"Keepygaga install state has invalid hosts: {path}")
    generation = value.get("upgrade_generation")
    if "upgrade_generation" in value and (
        not isinstance(generation, str)
        or not generation
        or not isinstance(value.get("installed_version"), str)
    ):
        raise HostSetupError(f"Keepygaga install state is invalid: {path}")
    return value, original


def _load_state(config_path: Path) -> dict[str, Any]:
    return _read_state_snapshot(config_path)[0]


def recorded_hosts(config_path: Path) -> list[str]:
    raw_hosts = _load_state(config_path).get("hosts", {})
    return [host for host in raw_hosts if host in SUPPORTED_HOSTS]


def _read_install_snapshot(config_path: Path) -> tuple[dict[str, Any], bytes | None]:
    state, snapshot = _read_state_snapshot(config_path, for_write=True)
    if "upgrade_generation" in state:
        _, recorded_parts = _release_version(
            state["installed_version"], label="recorded application version"
        )
        _, current_parts = _release_version(__version__, label="application version")
        if current_parts < recorded_parts:
            raise HostSetupError(
                "the Keepygaga runtime changed after this process started; restart the "
                "command before installing a host"
            )
    return state, snapshot


def _uv_tool_root() -> Path | None:
    prefix = Path(sys.prefix)
    receipt = prefix / "uv-receipt.toml"
    try:
        value = tomllib.loads(receipt.read_text(encoding="utf-8"))
        requirements = value["tool"]["requirements"]
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError):
        return None
    if prefix.name != "keepygaga" or not isinstance(requirements, list):
        return None
    if not any(
        isinstance(requirement, dict) and requirement.get("name") == "keepygaga"
        for requirement in requirements
    ):
        return None
    return prefix.parent.resolve()


def _channel() -> str:
    locations = (
        str(Path(sys.executable)).replace("\\", "/").rstrip("/") + "/",
        str(Path(sys.prefix)).replace("\\", "/").rstrip("/") + "/",
    )
    if _uv_tool_root() is not None:
        return "uv-tool"
    if any("/pipx/venvs/keepygaga/" in location for location in locations):
        return "pipx"
    return "python-package"


def _install_source() -> str:
    """Classify live PEP 610 metadata; a local archive does not prove provenance."""
    try:
        raw = distribution("keepygaga").read_text("direct_url.json")
        source = json.loads(raw) if raw else {}
    except (PackageNotFoundError, OSError, UnicodeError, ValueError):
        return "unknown"
    if not isinstance(source, dict):
        return "unknown"
    directory = source.get("dir_info")
    if isinstance(directory, dict):
        return "editable" if directory.get("editable") else "source-directory"
    if "vcs_info" in source:
        return "vcs"
    url = source.get("url")
    if not isinstance(url, str) or not isinstance(source.get("archive_info"), dict):
        return "unknown"
    version = re.escape(__version__)
    if re.fullmatch(
        rf"https://github\.com/TimWongUp/keepygaga/releases/download/v{version}/"
        rf"keepygaga-{version}-py3-none-any\.whl",
        url,
    ):
        return "release-wheel"
    return "local-archive" if url.startswith("file:") else "other-archive"


def _release_version(
    value: str, *, label: str = "latest version"
) -> tuple[str, tuple[int, int, int]]:
    match = _RELEASE_VERSION_RE.fullmatch(value.strip())
    if match is None:
        raise HostSetupError(f"{label} must be a stable release tag such as v0.7.3")
    parts = (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
    )
    return ".".join(str(part) for part in parts), parts


def _write_state(
    config_path: Path,
    memory_root: Path,
    hosts: Mapping[str, object],
    *,
    expected_original: bytes | None,
    installed_version: str | None = None,
    upgrade_generation: str | None = None,
) -> bytes:
    path = state_path(config_path)
    try:
        with _state_guard(config_path):
            live_state, live_snapshot = _read_state_snapshot(
                config_path, for_write=True
            )
            if live_snapshot != expected_original:
                raise HostSetupError(f"write conflict while updating {path}")
            generation = upgrade_generation or live_state.get("upgrade_generation")
            payload = {
                "schema_version": INSTALLER_SCHEMA_VERSION,
                "installed_version": installed_version or __version__,
                "install_channel": _channel(),
                "config_path": str(config_path.resolve()),
                "memory_root": str(memory_root.resolve()),
                "hosts": dict(hosts),
            }
            if isinstance(generation, str):
                payload["upgrade_generation"] = generation
            encoded = (
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            ).encode()
            atomic_write(path, encoded, expected_original=live_snapshot)
    except HostSetupError:
        raise
    except OSError as exc:
        raise HostSetupError(
            f"Keepygaga install state could not be written: {path}"
        ) from exc
    return encoded


def _call_host(
    host: str, action: str, config_path: Path, config: KeepygagaConfig
) -> dict[str, object]:
    if action == "remove_hooks":
        from keepygaga.host_adapters import remove_hooks

        return remove_hooks(host, config_path)
    module_name, setup_name, uninstall_name = _HOST_CALLS[host]
    selected = getattr(
        importlib.import_module(module_name),
        setup_name if action == "setup" else uninstall_name,
    )
    return selected(config_path, config)


def _host_state(host: str) -> dict[str, object]:
    del host
    return {
        "reconciled_version": __version__,
        "contract_version": CONTRACT_VERSION,
    }


def _stored_rules_path(previous: object) -> str | None:
    if not isinstance(previous, Mapping):
        return None
    raw = previous.get("rules_path")
    if isinstance(raw, str) and Path(raw).is_absolute():
        return raw
    return None


def _host_record(host: str, previous: object) -> dict[str, object]:
    """Version fields plus the rules path captured the first time it is known."""
    record = _host_state(host)
    stored = _stored_rules_path(previous)
    if stored is None:
        from keepygaga.host_adapters import host_rules_path

        resolved = host_rules_path(host)
        if resolved is not None:
            stored = str(resolved)
    if stored is not None:
        record["rules_path"] = stored
    return record


def _recorded_rules_path(config_path: Path, host: str) -> Path | None:
    hosts = _load_state(config_path).get("hosts", {})
    if not isinstance(hosts, Mapping):
        return None
    stored = _stored_rules_path(hosts.get(host))
    return Path(stored) if stored is not None else None


def delivery_rules_path(config_path: Path, host: str) -> Path | None:
    """Rules file for sync, doctor, and the block state in status.

    A path recorded at install wins. Current environment resolution is only
    the fallback for a host record that does not have one yet.
    """
    recorded = _recorded_rules_path(config_path, host)
    if recorded is not None:
        return recorded
    from keepygaga.host_adapters import host_rules_path

    return host_rules_path(host)


def _reconciliation_current(recorded: object, host: str) -> bool:
    if not isinstance(recorded, Mapping):
        return False
    expected = _host_state(host)
    return all(recorded.get(key) == value for key, value in expected.items())


def _remove_sibling_hooks(
    hosts: Sequence[str], config_path: Path, config: KeepygagaConfig
) -> dict[str, object]:
    """This runtime has no `hook run` command, so sibling Hook commands would fail."""
    results: dict[str, object] = {}
    for host in hosts:
        if host not in SUPPORTED_HOSTS:
            continue
        try:
            results[host] = _call_host(host, "remove_hooks", config_path, config)
        except HostSetupPartialError as exc:
            results[host] = {
                "status": "partial_commit",
                "message": str(exc),
                "components": exc.components,
            }
        except Exception as exc:
            results[host] = {"status": "failed", "message": str(exc)}
    return results


def install(
    config_path: Path,
    memory_root: Path,
    hosts: Sequence[str],
) -> dict[str, object]:
    if not hosts:
        raise HostSetupError("select at least one host")
    unknown = sorted(set(hosts) - set(SUPPORTED_HOSTS))
    if unknown:
        raise HostSetupError(f"unsupported hosts: {', '.join(unknown)}")
    existing_state, state_snapshot = _read_install_snapshot(config_path)
    config_result = ensure_config(config_path, memory_root)
    config = load_config(config_path)
    initialized = initialize_memory_tree(memory_root)
    if initialized.get("status") not in {"applied", "no_op"}:
        if initialized.get("status") == "partial_commit":
            raise HostSetupPartialError(
                "memory initialization partially committed",
                {"config": config_result, "memory": initialized},
            )
        raise HostSetupError(
            f"memory initialization failed: {initialized.get('message', initialized.get('status'))}"
        )
    raw_hosts = existing_state.get("hosts", {})
    state_hosts = dict(raw_hosts) if isinstance(raw_hosts, Mapping) else {}
    results: dict[str, object] = {}
    initialization_applied = (
        config_result.get("status") == "applied"
        or initialized.get("status") == "applied"
    )
    for host in dict.fromkeys(hosts):
        try:
            results[host] = _call_host(host, "setup", config_path, config)
        except HostSetupPartialError as exc:
            raise HostSetupPartialError(
                f"install partially applied before {host} failed: {exc}",
                {
                    "config": config_result,
                    "memory": initialized,
                    "hosts": {**results, host: exc.components},
                },
            ) from exc
        except HostSetupError as exc:
            if results or initialization_applied:
                raise HostSetupPartialError(
                    f"install partially applied before {host} failed: {exc}",
                    {
                        "config": config_result,
                        "memory": initialized,
                        "hosts": {
                            **results,
                            host: {"status": "failed", "message": str(exc)},
                        },
                    },
                ) from exc
            raise
        state_hosts[host] = _host_record(host, state_hosts.get(host))
        try:
            state_snapshot = _write_state(
                config_path,
                memory_root,
                state_hosts,
                expected_original=state_snapshot,
            )
        except HostSetupError as exc:
            raise HostSetupPartialError(
                f"{host} was installed but install state could not be updated: {exc}",
                {
                    "hosts": dict(results),
                    "state": {"status": "failed", "message": str(exc)},
                },
            ) from exc
    sibling_hooks = _remove_sibling_hooks(
        [host for host in state_hosts if host not in results], config_path, config
    )
    delivery = _deliver(config_path, memory_root)
    changed = (
        config_result.get("status") == "applied"
        or initialized.get("status") == "applied"
        or any(
            map(
                _wrote,
                (*results.values(), *sibling_hooks.values(), *delivery.values()),
            )
        )
    )
    # Removing Hooks and syncing the block do not make a sibling current.
    stale_hosts = [
        host
        for host, recorded in state_hosts.items()
        if host in SUPPORTED_HOSTS and not _reconciliation_current(recorded, host)
    ]
    return {
        "status": _install_status(changed, results, sibling_hooks, delivery),
        "version": __version__,
        "config": config_result,
        "memory": initialized,
        "hosts": results,
        **delivery,
        "state_path": str(state_path(config_path)),
        **({"sibling_hooks": sibling_hooks} if sibling_hooks else {}),
        **(
            {
                "stale_hosts": stale_hosts,
                "next_step": "run keepygaga repair --yes to reconcile stale_hosts",
            }
            if stale_hosts
            else {}
        ),
    }


def _wrote(value: object) -> bool:
    """Applied, partial, or a warning whose components still wrote a file."""
    if not isinstance(value, Mapping):
        return False
    status = value.get("status")
    if status in {"applied", "partial_commit"}:
        return True
    return status == "warning" and any(
        isinstance(part, Mapping)
        and (part.get("written") is True or part.get("status") == "applied")
        for part in value.values()
    )


def _statuses(parts: Iterable[object]) -> set[str]:
    return {str(part.get("status")) for part in parts if isinstance(part, Mapping)}


def _install_status(
    changed: bool,
    hosts: Mapping[str, object],
    sibling_hooks: Mapping[str, object],
    delivery: Mapping[str, object],
) -> str:
    """A failed sibling cleanup, sync, or watcher makes the whole install partial."""
    failures = (_statuses(sibling_hooks.values()) & {"failed", "partial_commit"}) | (
        _statuses(delivery.values()) & {"error"}
    )
    if failures:
        return "partial_commit" if changed else "error"
    if "warning" in _statuses(hosts.values()):
        return "warning"
    return "applied" if changed else "no_op"


def _deliver(config_path: Path, memory_root: Path) -> dict[str, dict[str, object]]:
    """Sync every recorded host and keep the background watcher in place."""
    from keepygaga.sync import sync_hosts

    synced: dict[str, object]
    watched: dict[str, object]
    try:
        synced = sync_hosts(config_path)
    except HostSetupError as exc:
        synced = {"status": "error", "message": str(exc)}
    try:
        watched = watcher.install(config_path, memory_root.resolve())
    except (HostSetupError, OSError, subprocess.SubprocessError) as exc:
        watched = {"status": "error", "message": str(exc)}
    return {"sync": synced, "watcher": watched}


def uninstall(config_path: Path, hosts: Sequence[str]) -> dict[str, object]:
    state, state_snapshot = _read_install_snapshot(config_path)
    raw_hosts = state.get("hosts", {})
    state_hosts = dict(raw_hosts) if isinstance(raw_hosts, Mapping) else {}
    selected_hosts = list(dict.fromkeys(hosts or tuple(state_hosts)))
    if not selected_hosts:
        raise HostSetupError(
            "no installed hosts were recorded; select a host explicitly"
        )
    unknown = sorted(set(selected_hosts) - set(SUPPORTED_HOSTS))
    if unknown:
        raise HostSetupError(f"unsupported hosts: {', '.join(unknown)}")
    config = load_config(config_path)
    results: dict[str, object] = {}
    for host in selected_hosts:
        try:
            results[host] = _call_host(host, "uninstall", config_path, config)
        except HostSetupPartialError as exc:
            raise HostSetupPartialError(
                f"uninstall partially applied before {host} failed: {exc}",
                {"hosts": {**results, host: exc.components}},
            ) from exc
        except HostSetupError as exc:
            if results:
                raise HostSetupPartialError(
                    f"uninstall partially applied before {host} failed: {exc}",
                    {
                        "hosts": {
                            **results,
                            host: {"status": "failed", "message": str(exc)},
                        }
                    },
                ) from exc
            raise
        state_hosts.pop(host, None)
        memory_root = (
            Path(config.memory.root).expanduser()
            if config.memory.root.strip()
            else default_memory_root()
        )
        try:
            state_snapshot = _write_state(
                config_path,
                memory_root,
                state_hosts,
                expected_original=state_snapshot,
            )
        except HostSetupError as exc:
            raise HostSetupPartialError(
                f"{host} was uninstalled but install state could not be updated: {exc}",
                {
                    "hosts": dict(results),
                    "state": {"status": "failed", "message": str(exc)},
                },
            ) from exc
    memory_root = (
        Path(config.memory.root).expanduser()
        if config.memory.root.strip()
        else default_memory_root()
    )
    watched: dict[str, object]
    try:
        watched = (
            watcher.uninstall()
            if not state_hosts
            else {"status": "no_op", "reason": "other hosts are still recorded"}
        )
    except (HostSetupError, OSError) as exc:
        watched = {"status": "error", "message": str(exc)}
    applied = "applied" in _statuses((*results.values(), watched))
    return {
        "status": (
            ("partial_commit" if applied else "error")
            if watched["status"] == "error"
            else "applied"
            if applied
            else "no_op"
        ),
        "hosts": results,
        "watcher": watched,
        "memory_preserved": str(memory_root.resolve()),
        "config_preserved": str(config_path.resolve()),
    }


def repair(config_path: Path) -> dict[str, object]:
    state = _load_state(config_path)
    raw_hosts = state.get("hosts", {})
    hosts = list(raw_hosts) if isinstance(raw_hosts, Mapping) else []
    if not hosts:
        raise HostSetupError("no installed hosts were recorded; run install first")
    config = load_config(config_path)
    if not config.memory.root.strip():
        raise HostSetupError("memory.root is not configured")
    return install(
        config_path,
        Path(config.memory.root).expanduser().resolve(),
        hosts,
    )


def _memory_root(config: KeepygagaConfig) -> Path:
    return Path(config.memory.root).expanduser().resolve()


def _block_status(
    host: str, config: KeepygagaConfig, config_path: Path | None = None
) -> str:
    from keepygaga.sync import block_status, render_block

    try:
        if config_path is None:
            from keepygaga.host_adapters import host_rules_path

            path = host_rules_path(host)
        else:
            path = delivery_rules_path(config_path, host)
        if path is None:
            return "missing"
        return block_status(path, render_block(config), root=_memory_root(config))
    except (HostSetupError, OSError, UnicodeError, ValueError):
        return "conflict"


def _wiring_status(host: str, config_path: Path, config: KeepygagaConfig) -> str:
    from keepygaga.host_adapters import host_wiring_current

    try:
        current = host_wiring_current(host, config_path, _memory_root(config))
    except (RuntimeError, OSError, ValueError):
        return "conflict"
    return "current" if current else "drift"


def _lifecycle_result(
    base: Mapping[str, object], action: str, reason: str
) -> dict[str, object]:
    return {**base, "action": action, "reason": reason}


def _recorded_channel_conflicts(state: Mapping[str, Any], live_channel: str) -> bool:
    recorded = state.get("install_channel")
    return recorded is not None and (
        not isinstance(recorded, str)
        or recorded not in {"uv-tool", "pipx", "python-package"}
        or recorded != live_channel
    )


def _runtime_lifecycle(
    state: Mapping[str, Any], *, latest_version: str, host: str
) -> tuple[dict[str, object], dict[str, object] | None]:
    latest, latest_parts = _release_version(latest_version)
    current, current_parts = _release_version(__version__, label="application version")
    live_channel = _channel()
    base: dict[str, object] = {
        "action": "no_op",
        "current_version": current,
        "latest_version": latest,
        "install_channel": live_channel,
        "install_source": _install_source(),
        "host": host,
    }
    tool_root = _uv_tool_root()
    if live_channel == "uv-tool" and tool_root is not None:
        base["tool_root"] = str(tool_root)
    if _recorded_channel_conflicts(state, live_channel):
        return base, _lifecycle_result(
            base,
            "manual_review",
            "the live installation owner differs from or is not supported by the recorded owner",
        )
    if live_channel == "python-package":
        return base, _lifecycle_result(
            base,
            "manual_review",
            "the installation owner is unknown; matching versions do not verify a release runtime",
        )
    if (
        live_channel == "uv-tool"
        and base["install_source"] != "release-wheel"
        and not (
            base["install_source"] == "local-archive" and current_parts == latest_parts
        )
    ):
        return base, _lifecycle_result(
            base,
            "manual_review",
            "the installation source is not a confirmed official Release URL; "
            "verify its origin before replacing the runtime",
        )
    if current_parts < latest_parts:
        if live_channel != "uv-tool":
            return base, _lifecycle_result(
                base,
                "manual_review",
                f"automatic update is unsupported for {live_channel}",
            )
        return base, _lifecycle_result(
            base, "update", "a newer official release is available"
        )
    if current_parts > latest_parts:
        return base, _lifecycle_result(
            base,
            "manual_review",
            "the running version is newer than the selected official release",
        )
    return base, None


def _memory_source_status(doctor: Mapping[str, object]) -> object:
    checks = doctor.get("checks")
    if not isinstance(checks, list):
        return None
    memory_check = next(
        (
            check
            for check in checks
            if isinstance(check, Mapping) and check.get("id") == "memory_tree"
        ),
        None,
    )
    if not isinstance(memory_check, Mapping):
        return None
    details = memory_check.get("details")
    return details.get("source_status") if isinstance(details, Mapping) else None


def _host_drift(host_status: Mapping[str, object]) -> tuple[str, str] | None:
    block = host_status["block"]
    if block != "current":
        return "repair", f"the current host managed block is {block}"
    wiring = host_status["wiring"]
    if wiring != "current":
        return (
            "manual_review" if wiring == "conflict" else "repair",
            f"the current host legacy cleanup or Memory Root access is {wiring}",
        )
    if host_status.get("watcher") not in {"current", "unsupported"}:
        return "repair", "the background sync LaunchAgent is not current"
    return None


def _configured_lifecycle(
    config_path: Path,
    config: KeepygagaConfig,
    state: Mapping[str, Any],
    doctor: Mapping[str, object],
    *,
    host: str,
    base: Mapping[str, object],
    host_status: Mapping[str, object],
) -> dict[str, object]:
    if not config_path.exists() or not config.memory.root.strip():
        return _lifecycle_result(
            base, "initialize", "Keepygaga user data has not been configured"
        )
    raw_hosts = state.get("hosts", {})
    hosts = raw_hosts if isinstance(raw_hosts, Mapping) else {}
    if _memory_source_status(doctor) == "not_initialized":
        action = "repair" if hosts else "initialize"
        return _lifecycle_result(
            base, action, "the configured Memory Root is not initialized"
        )
    if doctor.get("status") == "error":
        return _lifecycle_result(
            base,
            "manual_review",
            "Doctor found an error that must be resolved before changing the installation",
        )
    block = host_status["block"]
    if block == "conflict":
        return _lifecycle_result(
            base,
            "manual_review",
            "the current host managed block has conflicting ownership markers",
        )
    if host not in hosts:
        return _lifecycle_result(
            base, "activate", "the current host is not recorded as active"
        )
    host_state = hosts[host]
    drift = _host_drift(host_status)
    if drift is not None:
        return _lifecycle_result(base, *drift)
    if not _reconciliation_current(host_state, host):
        return _lifecycle_result(
            base,
            "repair",
            "the current host reconciliation state is stale",
        )
    if state.get("installed_version") != __version__ or state.get(
        "install_channel"
    ) != base.get("install_channel"):
        return _lifecycle_result(
            base,
            "repair",
            "the observational install version or channel is stale",
        )
    return _lifecycle_result(
        base, "no_op", "runtime and current host are already current"
    )


def _lifecycle_plan(
    config_path: Path,
    config: KeepygagaConfig,
    state: Mapping[str, Any],
    doctor: Mapping[str, object],
    *,
    latest_version: str,
    host: str,
    host_status: Mapping[str, object],
) -> dict[str, object]:
    base, runtime_result = _runtime_lifecycle(
        state,
        latest_version=latest_version,
        host=host,
    )
    if runtime_result is not None and runtime_result["action"] == "manual_review":
        return runtime_result
    configured_result = _configured_lifecycle(
        config_path,
        config,
        state,
        doctor,
        host=host,
        base=base,
        host_status=host_status,
    )
    if configured_result["action"] == "manual_review":
        return configured_result
    return runtime_result or configured_result


def status(
    config_path: Path,
    *,
    latest_version: str | None = None,
    host: str | None = None,
) -> dict[str, object]:
    if (latest_version is None) != (host is None):
        raise HostSetupError(
            "status planning requires --latest-version and --host together"
        )
    state = _load_state(config_path)
    config = load_config(config_path)
    raw_hosts = state.get("hosts", {})
    hosts = list(raw_hosts) if isinstance(raw_hosts, Mapping) else []
    checked_hosts = hosts if host is None else [host]
    ready = bool(config.memory.root.strip()) and _memory_root(config).is_dir()
    watcher_state = (
        watcher.status(config_path, _memory_root(config)) if ready else "unchecked"
    )
    host_statuses = {
        selected: {
            "recorded": selected in hosts,
            "block": (
                block := (
                    _block_status(selected, config, config_path)
                    if ready
                    else "unchecked"
                )
            ),
            "wiring": (
                _wiring_status(selected, config_path, config)
                if selected in hosts and block == "current"
                else "unchecked"
            ),
            "watcher": watcher_state,
            "live_verified": False,
        }
        for selected in checked_hosts
    }
    doctor = run_doctor(config_path)
    payload: dict[str, object] = {
        "status": "ok" if doctor.get("status") != "error" else "error",
        "application_version": __version__,
        "install_channel": _channel(),
        "install_source": _install_source(),
        "recorded_application_version": state.get("installed_version"),
        "recorded_install_channel": state.get("install_channel"),
        "config_path": str(config_path.resolve()),
        "memory_root": config.memory.root or None,
        "memory_limits": config.memory.limits.as_dict(),
        "limits_source": config.limits_source,
        "doctor": doctor.get("status"),
        "watcher": watcher_state,
        "hosts": {
            selected: snapshot
            for selected, snapshot in host_statuses.items()
            if selected in hosts
        },
        "note": "状态文件仅用于发现；宿主 live 配置与官方诊断仍是最终证据。",
    }
    if latest_version is not None and host is not None:
        payload["lifecycle"] = _lifecycle_plan(
            config_path,
            config,
            state,
            doctor,
            latest_version=latest_version,
            host=host,
            host_status=host_statuses[host],
        )
    return payload


def upgrade(config_path: Path, *, apply: bool) -> dict[str, object]:
    """A versioned wheel requires explicit replacement, not manager discovery."""
    del config_path, apply
    return {
        "status": "manual_review",
        "install_channel": _channel(),
        "install_source": _install_source(),
        "message": (
            "Automatic upgrade is unavailable. Download the selected official GitHub "
            "Release wheel and SHA256SUMS, verify the wheel, and confirm the existing "
            "installation source before replacing it through its package manager. "
            "For a confirmed uv tool install, retain its UV_TOOL_DIR and run "
            "uv tool install --force /absolute/path/keepygaga-X.Y.Z-py3-none-any.whl. "
            "Start the installed launcher again to verify the selected version, then "
            "run keepygaga install --yes --host HOST for each intended host. "
            "No runtime or host configuration was changed."
        ),
        "release_url": "https://github.com/TimWongUp/keepygaga/releases/latest",
    }
