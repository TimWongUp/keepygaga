"""Codex host: global-rules block, Memory Root write access, and legacy cleanup."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomlkit
from filelock import FileLock
from filelock import Timeout as FileLockTimeout
from tomlkit.exceptions import TOMLKitError

from keepygaga import __version__
from keepygaga.config import KeepygagaConfig
from keepygaga.host_common import (
    END_MARKER,
    START_MARKER,
    DuplicateJsonKeyError,
    HostSetupError,
    HostSetupPartialError,
    atomic_write,
    captured_output,
    captured_streams,
    dangling_rules_symlink,
    ensure_regular_target,
    exclusive_backup,
    json_result,
    load_legacy_contract,
    parse_managed_block,
    remove_managed_contract,
    resolve_rules_path,
    run_captured,
    unique_json_object,
    validate_host_source,
)
from keepygaga.launchers import resolve_launcher
from keepygaga.legacy_hooks import strip_fragment, strip_owned_hooks
from keepygaga.sync import Rendering, planned_rules, render_block, write_rules

FULL_ACCESS = "danger-full-access"
READ_ONLY = "read-only"


def _read_codex_rules_candidate(
    path: Path, *, missing_if_dangling: bool = False
) -> tuple[bytes | None, str]:
    """Read a Codex rules candidate without changing its original bytes."""
    if missing_if_dangling and dangling_rules_symlink(path):
        return None, ""
    target = resolve_rules_path(path)
    if not target.exists():
        return None, ""
    try:
        original = target.read_bytes()
        return original, original.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise HostSetupError(f"could not read UTF-8 file: {path}") from exc


def _select_codex_rules_candidate(
    codex_home: Path, *, missing_if_dangling: bool = False
) -> tuple[Path, bytes | None, str]:
    override = codex_home / "AGENTS.override.md"
    agents = codex_home / "AGENTS.md"
    override_original, override_text = _read_codex_rules_candidate(
        override, missing_if_dangling=missing_if_dangling
    )
    agents_original, agents_text = _read_codex_rules_candidate(
        agents, missing_if_dangling=missing_if_dangling
    )
    if override_original is not None and override_text.strip():
        if START_MARKER in agents_text or END_MARKER in agents_text:
            parse_managed_block(agents_text, source=str(agents))
            raise HostSetupError(
                f"non-effective Codex rules candidate contains a stale Keepygaga "
                f"managed block: {agents}"
            )
        return override, override_original, override_text
    return agents, agents_original, agents_text


def resolve_codex_agents_path(codex_home: Path) -> Path:
    target, _original, _text = _select_codex_rules_candidate(codex_home)
    return target


def reconcile_codex_rules(
    codex_home: Path,
    rendering: Rendering,
    *,
    root: Path,
    backup: bool = True,
) -> dict[str, object]:
    target, original, _existing = _select_codex_rules_candidate(codex_home)
    return write_rules(
        target, rendering, root=root, backup=backup, expected_original=original
    )


def _run_codex(
    codex_binary: Path,
    codex_home: Path,
    arguments: list[str],
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["CODEX_HOME"] = str(codex_home)
    try:
        return run_captured(
            [str(codex_binary), *arguments],
            timeout=30,
            env=environment,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HostSetupError(f"Codex CLI could not be executed: {exc}") from exc


def _windows_codex_desktop_candidates() -> tuple[Path, ...]:
    if sys.platform != "win32" or not (
        local_app_data := os.environ.get("LOCALAPPDATA")
    ):
        return ()
    desktop_root = Path(local_app_data) / "OpenAI" / "Codex" / "bin"
    discovered: list[tuple[int, Path]] = []
    try:
        for candidate in [
            desktop_root / "codex.exe",
            *desktop_root.glob("*/codex.exe"),
        ]:
            try:
                discovered.append((candidate.stat().st_mtime_ns, candidate))
            except OSError:
                continue
    except OSError:
        pass
    ordered = sorted(
        discovered,
        key=lambda item: (item[0], str(item[1]).casefold()),
        reverse=True,
    )
    return tuple(candidate for _modified, candidate in ordered)


def _codex_binary_candidates(codex_binary: Path | None) -> tuple[Path, ...]:
    if codex_binary is not None:
        return (Path(os.path.abspath(codex_binary.expanduser())),)
    candidates: list[Path] = []
    configured = os.environ.get("CODEX_CLI_PATH")
    discovered = ([Path(configured)] if configured else []) + list(
        _windows_codex_desktop_candidates()
    )
    for directory in os.get_exec_path():
        if found := shutil.which("codex", path=directory):
            discovered.append(Path(found))
    for candidate in discovered:
        resolved = candidate.expanduser().resolve()
        if resolved not in candidates:
            candidates.append(resolved)
    return tuple(candidates)


def _select_codex_binary(codex_binary: Path | None) -> Path:
    for candidate in _codex_binary_candidates(codex_binary):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise HostSetupError("Codex CLI could not be located")


def _read_config(path: Path) -> tuple[bytes | None, str]:
    ensure_regular_target(path)
    try:
        original = path.read_bytes() if path.exists() else None
        return original, original.decode("utf-8") if original is not None else ""
    except (OSError, UnicodeError) as exc:
        raise HostSetupError(f"Codex config could not be read: {path}") from exc


def _parsed_config(text: str, path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise HostSetupError(f"Codex config is invalid TOML: {path}") from exc


def _has_legacy_mcp(codex_home: Path) -> bool:
    path = codex_home / "config.toml"
    _original, text = _read_config(path)
    servers = _parsed_config(text, path).get("mcp_servers")
    return isinstance(servers, Mapping) and any(
        isinstance(key, str) and key.casefold() == "keepygaga" for key in servers
    )


def _keepygaga_registered(binary: Path, codex_home: Path) -> bool:
    current = _run_codex(binary, codex_home, ["mcp", "get", "keepygaga", "--json"])
    if current.returncode == 0:
        return True
    if "No MCP server named" in captured_streams(current):
        return False
    detail = captured_output(current) or "unknown Codex error"
    raise HostSetupError(f"Codex MCP registration could not be read: {detail}")


def remove_codex_mcp(
    codex_home: Path, *, codex_binary: Path | None = None
) -> dict[str, object]:
    """Remove the `keepygaga` MCP server an earlier release registered."""
    config_file = codex_home / "config.toml"
    if not _has_legacy_mcp(codex_home):
        return json_result("no_op", key="keepygaga")
    binary = _select_codex_binary(codex_binary)
    if not _keepygaga_registered(binary, codex_home):
        return json_result("no_op", key="keepygaga")
    original, _text = _read_config(config_file)
    backup = exclusive_backup(config_file, original) if original is not None else None
    removed = _run_codex(binary, codex_home, ["mcp", "remove", "keepygaga"])
    if removed.returncode != 0:
        detail = captured_output(removed) or "unknown Codex error"
        raise HostSetupError(f"Codex MCP removal failed: {detail}")
    if _keepygaga_registered(binary, codex_home):
        raise HostSetupPartialError(
            "Codex accepted the MCP removal but the registration remains",
            {
                "mcp": json_result(
                    "applied",
                    key="keepygaga",
                    verified=False,
                    backup=str(backup) if backup else None,
                )
            },
        )
    return json_result(
        "applied", key="keepygaga", backup=str(backup) if backup else None
    )


def _covered(root: Path, writable: object) -> bool:
    if not isinstance(writable, list):
        return False
    for item in writable:
        if not isinstance(item, str):
            continue
        candidate = Path(item).expanduser()
        if candidate.is_absolute() and root.is_relative_to(candidate.resolve()):
            return True
    return False


@dataclass(frozen=True)
class FilePlan:
    """`content` is None when the file needs no change."""

    path: Path
    original: bytes | None
    content: bytes | None


def _prepare_codex_access(codex_home: Path, root: Path) -> FilePlan:
    """Add Memory Root to `sandbox_workspace_write.writable_roots` unless covered."""
    path = codex_home / "config.toml"
    original, text = _read_config(path)
    parsed = _parsed_config(text, path)
    section = parsed.get("sandbox_workspace_write", {})
    if parsed.get("sandbox_mode") == FULL_ACCESS or (
        isinstance(section, Mapping) and _covered(root, section.get("writable_roots"))
    ):
        return FilePlan(path, original, None)
    try:
        document = tomlkit.parse(text)
        table = document.get("sandbox_workspace_write")
        if table is None:
            table = tomlkit.table()
            document["sandbox_workspace_write"] = table
        roots = table.get("writable_roots")
        if roots is None:
            roots = tomlkit.array()
            table["writable_roots"] = roots
        if not isinstance(roots, list):
            raise HostSetupError(
                f"sandbox_workspace_write.writable_roots must be an array: {path}"
            )
        roots.append(str(root))
        rendered = tomlkit.dumps(document)
    except (TOMLKitError, AttributeError, TypeError) as exc:
        raise HostSetupError(
            f"Codex sandbox config could not be updated: {exc}"
        ) from exc
    return FilePlan(path, original, rendered.encode("utf-8"))


def _codex_access(codex_home: Path, root: Path) -> dict[str, object]:
    """Grant access, but warn when a read-only sandbox makes the grant ineffective."""
    result = _apply(_prepare_codex_access(codex_home, root))
    path = codex_home / "config.toml"
    if _parsed_config(_read_config(path)[1], path).get("sandbox_mode") != READ_ONLY:
        return result
    return {
        **result,
        "status": "warning",
        "written": result["status"] == "applied",
        "message": "the Codex sandbox is read-only, so the Memory Root write access "
        "has no effect; sandbox_mode was left unchanged",
    }


def _changed(value: object) -> bool:
    return isinstance(value, Mapping) and (
        value.get("status") == "applied" or value.get("written") is True
    )


def _apply(plan: FilePlan) -> dict[str, object]:
    if plan.content is None or plan.content == plan.original:
        return json_result("no_op", path=str(plan.path))
    status, backup = atomic_write(
        plan.path, plan.content, expected_original=plan.original
    )
    return json_result(status, path=str(plan.path), backup=backup)


def _load_codex_hooks(path: Path) -> tuple[bytes | None, dict[str, Any]]:
    ensure_regular_target(path)
    original = path.read_bytes() if path.exists() else None
    if original is None:
        return None, {}
    try:
        loaded = json.loads(
            original.decode("utf-8"), object_pairs_hook=unique_json_object
        )
    except DuplicateJsonKeyError as exc:
        raise HostSetupError(
            f"Codex hooks file contains duplicate JSON key {exc.args[0]!r}: {path}"
        ) from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise HostSetupError(f"Codex hooks file is invalid JSON: {path}") from exc
    if not isinstance(loaded, dict):
        raise HostSetupError(f"Codex hooks file must be an object: {path}")
    return original, loaded


def hook_launcher() -> Path | None:
    try:
        return resolve_launcher("keepygaga")
    except RuntimeError:
        return None


def _prepare_codex_hook_strip(codex_home: Path, config_path: Path) -> FilePlan:
    path = codex_home / "hooks.json"
    original, existing = _load_codex_hooks(path)
    if original is None:
        return FilePlan(path, None, None)
    fragment = strip_fragment(
        "codex", launcher=hook_launcher(), config_path=config_path.resolve()
    )
    try:
        merged = strip_owned_hooks(existing, fragment)
    except Exception as exc:
        raise HostSetupError(f"Keepygaga rejected Codex hooks: {exc}") from exc
    if merged == existing:
        return FilePlan(path, original, None)
    encoded = (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return FilePlan(path, original, encoded)


def _resolve_codex_home(codex_home: Path | None, *, create: bool) -> Path:
    if codex_home is not None:
        raw_home = codex_home.expanduser()
    else:
        configured_home = os.environ.get("CODEX_HOME", "").strip()
        raw_home = (
            Path(configured_home).expanduser()
            if configured_home
            else Path.home() / ".codex"
        )
    if not raw_home.is_absolute():
        raise HostSetupError(f"Codex home must be an absolute path: {raw_home}")
    if raw_home.is_symlink():
        raise HostSetupError(f"Codex home must not be a symlink: {raw_home}")
    selected_home = raw_home.resolve()
    if selected_home.exists() and not selected_home.is_dir():
        raise HostSetupError(f"Codex home is not a directory: {selected_home}")
    if create:
        try:
            selected_home.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HostSetupError(f"Codex home could not be created: {exc}") from exc
    return selected_home


def codex_home_path() -> Path | None:
    home = _resolve_codex_home(None, create=False)
    return home if home.is_dir() else None


def codex_wiring_current(config_path: Path, root: Path) -> bool:
    home = codex_home_path()
    if home is None:
        return False
    hooks = _prepare_codex_hook_strip(home, config_path)
    access = _prepare_codex_access(home, root)
    return (
        not _has_legacy_mcp(home) and hooks.content is None and access.content is None
    )


def _run_steps(
    steps: list[tuple[str, Callable[[], dict[str, object]]]],
) -> dict[str, object]:
    components: dict[str, object] = {}
    for name, step in steps:
        try:
            components[name] = step()
        except HostSetupPartialError as exc:
            components.update(exc.components)
            raise HostSetupPartialError(str(exc), components) from exc
        except Exception as exc:
            if any(_changed(value) for value in components.values()):
                raise HostSetupPartialError(str(exc), components) from exc
            if isinstance(exc, HostSetupError):
                raise
            raise HostSetupError(str(exc)) from exc
    return components


def _locked(home: Path, action: Callable[[], dict[str, object]]) -> dict[str, object]:
    lock = FileLock(str(home / ".keepygaga-host-setup.lock"), timeout=30)
    try:
        lock.acquire()
    except (FileLockTimeout, OSError) as exc:
        raise HostSetupError(f"Codex setup lock could not be acquired: {exc}") from exc
    try:
        return action()
    finally:
        lock.release()


def _overall(components: Mapping[str, object]) -> str:
    if any(
        isinstance(value, Mapping) and value.get("status") == "warning"
        for value in components.values()
    ):
        return "warning"
    return "applied" if any(map(_changed, components.values())) else "no_op"


def setup_codex_host(
    config_path: Path,
    config: KeepygagaConfig,
    *,
    codex_home: Path | None = None,
    codex_binary: Path | None = None,
) -> dict[str, object]:
    root = validate_host_source(config_path, config)
    home = _resolve_codex_home(codex_home, create=True)
    rendering = render_block(config)

    def run() -> dict[str, object]:
        hooks = _prepare_codex_hook_strip(home, config_path)
        target, _original, _text = _select_codex_rules_candidate(home)
        planned_rules(target, rendering, root=root)
        return _run_steps(
            [
                ("mcp", lambda: remove_codex_mcp(home, codex_binary=codex_binary)),
                ("access", lambda: _codex_access(home, root)),
                ("rules", lambda: reconcile_codex_rules(home, rendering, root=root)),
                ("hooks", lambda: _apply(hooks)),
            ]
        )

    components = _locked(home, run)
    return json_result(
        _overall(components),
        host="codex",
        version=__version__,
        **components,
        restart_required=True,
    )


def remove_codex_rules(codex_home: Path) -> dict[str, object]:
    legacy = load_legacy_contract()
    target, original, existing = _select_codex_rules_candidate(
        codex_home, missing_if_dangling=True
    )
    if dangling_rules_symlink(target):
        return json_result(
            "skipped",
            path=str(target),
            reason="rules file is a dangling symlink",
        )
    if original is None:
        return json_result(
            "no_op", path=str(target), reason="global rules file was not found"
        )
    removed = remove_managed_contract(existing, source=str(target), legacy=legacy)
    # Replace the real file. os.replace on the symlink would remove the link.
    resolved = resolve_rules_path(target)
    status, backup = atomic_write(
        resolved, removed.encode("utf-8"), expected_original=original
    )
    return json_result(status, path=str(target), backup=backup)


def remove_codex_hooks(config_path: Path) -> dict[str, object]:
    """Strip only Keepygaga-owned Hook commands from the default Codex home."""
    home = codex_home_path()
    if home is None:
        return json_result("no_op", reason="Codex home was not found")
    return _locked(home, lambda: _apply(_prepare_codex_hook_strip(home, config_path)))


def uninstall_codex_host(
    config_path: Path,
    config: KeepygagaConfig,
    *,
    codex_home: Path | None = None,
    codex_binary: Path | None = None,
) -> dict[str, object]:
    del config
    home = _resolve_codex_home(codex_home, create=False)
    if not home.exists():
        skipped = json_result(
            "no_op", reason="Codex home was not found", path=str(home)
        )
        return json_result(
            "no_op",
            host="codex",
            version=__version__,
            rules=skipped,
            mcp=skipped,
            hooks=skipped,
            restart_required=True,
        )

    def run() -> dict[str, object]:
        hooks = _prepare_codex_hook_strip(home, config_path)
        _target, original, existing = _select_codex_rules_candidate(
            home, missing_if_dangling=True
        )
        if original is not None:
            remove_managed_contract(
                existing, source=str(_target), legacy=load_legacy_contract()
            )
        return _run_steps(
            [
                ("rules", lambda: remove_codex_rules(home)),
                ("hooks", lambda: _apply(hooks)),
                ("mcp", lambda: remove_codex_mcp(home, codex_binary=codex_binary)),
            ]
        )

    components = _locked(home, run)
    return json_result(
        _overall(components),
        host="codex",
        version=__version__,
        **components,
        restart_required=True,
    )
