"""Claude Code, WorkBuddy, Antigravity CLI, Grok, and Hermes host adapters.

Setup writes the managed block into the host's global rules and grants Memory Root
access where the host has a verified setting. Setup, repair, and uninstall also remove
the `keepygaga` MCP registration and Keepygaga-owned Hooks left by earlier releases,
without touching any other MCP server, Hook, or rules text.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tomllib
from collections.abc import Callable, Mapping, MutableMapping
from copy import deepcopy
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

from filelock import FileLock
from filelock import Timeout as FileLockTimeout

from keepygaga import __version__
from keepygaga.config import KeepygagaConfig
from keepygaga.host_common import (
    DuplicateJsonKeyError,
    HostSetupError,
    HostSetupPartialError,
    atomic_write,
    dangling_rules_symlink,
    ensure_regular_target,
    ensure_safe_parent,
    exclusive_backup,
    json_result,
    load_legacy_contract,
    parse_managed_block,
    read_utf8,
    remove_managed_contract,
    resolve_rules_path,
    run_captured,
    unique_json_object,
    validate_host_source,
)
from keepygaga.host_setup import (
    codex_home_path,
    codex_wiring_current,
    hook_launcher,
    remove_codex_hooks,
    resolve_codex_agents_path,
)
from keepygaga.legacy_hooks import strip_fragment, strip_owned_hooks
from keepygaga.sync import Rendering, planned_rules, render_block, write_rules

SUPPORTED_HOSTS = (
    "codex",
    "claude-code",
    "workbuddy",
    "grok",
    "hermes",
    "antigravity",
)


def _yaml_runtime() -> Any:
    from ruamel.yaml import YAML

    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    return yaml


@dataclass(frozen=True)
class FilePlan:
    path: Path
    original: bytes | None
    content: bytes | None

    @property
    def changed(self) -> bool:
        return self.content is not None and self.content != self.original


def _ensure_plain_directory(path: Path, label: str) -> None:
    try:
        if path.is_symlink() or path.is_junction():
            raise HostSetupError(f"{label} must not be a link: {path}")
        if path.exists() and not path.is_dir():
            raise HostSetupError(f"{label} is not a directory: {path}")
    except OSError as exc:
        raise HostSetupError(f"{label} could not be inspected: {path}") from exc


def _workbuddy_legacy_mcp_path(home: Path) -> Path:
    legacy_home = home.parent / ".codebuddy"
    _ensure_plain_directory(legacy_home, "workbuddy legacy home")
    return legacy_home / ".mcp.json"


@dataclass(frozen=True)
class JsonHostSpec:
    host: str
    default_home: str
    rules_relative: Path
    mcp_path: Callable[[Path], Path]
    hook_relative: Path
    hook_fragment: str
    legacy_mcp_path: Callable[[Path], Path] | None = None
    # Settings key verified for granting a directory; None when unverified.
    grants_access: bool = False


CLAUDE_CODE = JsonHostSpec(
    host="claude-code",
    default_home=".claude",
    rules_relative=Path("CLAUDE.md"),
    mcp_path=lambda home: (
        (home if os.environ.get("CLAUDE_CONFIG_DIR") else home.parent) / ".claude.json"
    ),
    hook_relative=Path("settings.json"),
    hook_fragment="claude",
    grants_access=True,
)

WORKBUDDY = JsonHostSpec(
    host="workbuddy",
    default_home=".workbuddy",
    rules_relative=Path("CODEBUDDY.md"),
    mcp_path=lambda home: home / "mcp.json",
    hook_relative=Path("settings.json"),
    hook_fragment="workbuddy",
    legacy_mcp_path=_workbuddy_legacy_mcp_path,
)

ANTIGRAVITY = JsonHostSpec(
    host="antigravity",
    default_home=".gemini",
    rules_relative=Path("AGENTS.md"),
    mcp_path=lambda home: home / "config" / "mcp_config.json",
    hook_relative=Path("config/hooks.json"),
    hook_fragment="antigravity",
)

JSON_HOSTS = {spec.host: spec for spec in (CLAUDE_CODE, WORKBUDDY, ANTIGRAVITY)}
_DEFAULT_HOMES = {
    **{spec.host: spec.default_home for spec in JSON_HOSTS.values()},
    "grok": ".grok",
    "hermes": ".hermes",
}


def _resolve_home(
    selected: Path | None, default_name: str, label: str, *, create: bool = True
) -> Path:
    if (
        selected is None
        and label == "claude-code"
        and os.environ.get("CLAUDE_CONFIG_DIR")
    ):
        selected = Path(os.environ["CLAUDE_CONFIG_DIR"])
    raw = selected.expanduser() if selected is not None else Path.home() / default_name
    if not raw.is_absolute():
        raise HostSetupError(f"{label} home must be an absolute path: {raw}")
    if raw.is_symlink():
        raise HostSetupError(f"{label} home must not be a symlink: {raw}")
    home = raw.resolve()
    if home.exists() and not home.is_dir():
        raise HostSetupError(f"{label} home is not a directory: {home}")
    if create:
        try:
            home.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HostSetupError(f"{label} home could not be created: {exc}") from exc
    return home


def _load_json_object(path: Path) -> tuple[bytes | None, dict[str, Any]]:
    # Refuse linked subdirectories such as ~/.gemini/config before any write.
    ensure_safe_parent(path)
    ensure_regular_target(path)
    if not path.exists():
        return None, {}
    try:
        original = path.read_bytes()
        loaded = json.loads(
            original.decode("utf-8"), object_pairs_hook=unique_json_object
        )
    except DuplicateJsonKeyError as exc:
        raise HostSetupError(
            f"host config contains duplicate JSON key {exc.args[0]!r}: {path}"
        ) from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HostSetupError(f"host config is invalid JSON: {path}") from exc
    if not isinstance(loaded, dict):
        raise HostSetupError(f"host config must be a JSON object: {path}")
    return original, loaded


def _json_bytes(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _load_yaml_object(path: Path) -> tuple[bytes | None, dict[str, Any]]:
    from ruamel.yaml.error import YAMLError

    ensure_safe_parent(path)
    ensure_regular_target(path)
    if not path.exists():
        return None, {}
    try:
        original = path.read_bytes()
        loaded = _yaml_runtime().load(original.decode("utf-8"))
    except (OSError, UnicodeError, YAMLError) as exc:
        raise HostSetupError(f"host config is invalid YAML: {path}") from exc
    if loaded is None:
        return original, {}
    if not isinstance(loaded, dict):
        raise HostSetupError(f"host config must be a YAML mapping: {path}")
    return original, loaded


def _yaml_bytes(value: Mapping[str, Any]) -> bytes:
    rendered = StringIO()
    _yaml_runtime().dump(value, rendered)
    return rendered.getvalue().encode("utf-8")


def _plain_data(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain_data(nested) for key, nested in value.items()}
    if isinstance(value, list):
        return [_plain_data(nested) for nested in value]
    return value


def _absent(path: Path, kind: str) -> dict[str, object]:
    return json_result("no_op", path=str(path), reason=f"{kind} was not found")


def _apply(plan: FilePlan, kind: str) -> dict[str, object]:
    if not plan.changed:
        if plan.original is None:
            return _absent(plan.path, kind)
        return json_result("no_op", path=str(plan.path))
    status, backup = atomic_write(
        plan.path, plan.content or b"", expected_original=plan.original
    )
    return json_result(status, path=str(plan.path), backup=backup)


def _hook_fragment(host: str, config_path: Path) -> dict[str, Any]:
    return strip_fragment(
        host, launcher=hook_launcher(), config_path=config_path.resolve()
    )


def _without_keepygaga_mcp(loaded: dict[str, Any], path: Path) -> dict[str, Any]:
    merged = dict(loaded)
    servers = loaded.get("mcpServers")
    if servers is not None and not isinstance(servers, Mapping):
        raise HostSetupError(f"mcpServers must be an object: {path}")
    if isinstance(servers, Mapping):
        matching = [
            key
            for key in servers
            if isinstance(key, str) and key.casefold() == "keepygaga"
        ]
        if len(matching) > 1:
            raise HostSetupError(
                f"multiple case-insensitive Keepygaga MCP registrations: {path}"
            )
        if matching:
            merged["mcpServers"] = {
                key: value for key, value in servers.items() if key != matching[0]
            }
    disabled = loaded.get("disabledMcpServers")
    if disabled is not None:
        if not isinstance(disabled, list) or not all(
            isinstance(key, str) for key in disabled
        ):
            raise HostSetupError(f"disabledMcpServers must be a string list: {path}")
        kept = [key for key in disabled if key.casefold() != "keepygaga"]
        if kept != disabled:
            merged["disabledMcpServers"] = kept
    return merged


def _mcp_removal_plan(path: Path) -> FilePlan:
    original, loaded = _load_json_object(path)
    merged = _without_keepygaga_mcp(loaded, path)
    return FilePlan(path, original, None if merged == loaded else _json_bytes(merged))


def _covered(root: Path, directories: object) -> bool:
    if not isinstance(directories, list):
        return False
    for item in directories:
        if isinstance(item, str):
            candidate = Path(item).expanduser()
            if candidate.is_absolute() and root.is_relative_to(candidate.resolve()):
                return True
    return False


def _with_claude_access(settings: dict[str, Any], root: Path, path: Path) -> None:
    """Grant Memory Root via `permissions.additionalDirectories` unless covered."""
    permissions = settings.setdefault("permissions", {})
    if not isinstance(permissions, dict):
        raise HostSetupError(f"permissions must be an object: {path}")
    directories = permissions.get("additionalDirectories", [])
    if not isinstance(directories, list):
        raise HostSetupError(
            f"permissions.additionalDirectories must be a list: {path}"
        )
    if not _covered(root, directories):
        permissions["additionalDirectories"] = [*directories, str(root)]


def _settings_plan(
    spec: JsonHostSpec, home: Path, config_path: Path, root: Path | None
) -> FilePlan:
    path = home / spec.hook_relative
    original, existing = _load_json_object(path)
    try:
        merged = strip_owned_hooks(
            existing, _hook_fragment(spec.hook_fragment, config_path)
        )
    except Exception as exc:
        raise HostSetupError(f"Keepygaga rejected host hooks: {exc}") from exc
    if root is not None and spec.grants_access:
        _with_claude_access(merged, root, path)
    return FilePlan(path, original, None if merged == existing else _json_bytes(merged))


def _check_rules_target(path: Path) -> None:
    # The same resolution atomic replacement uses, run before anything is written.
    resolve_rules_path(path)


def _rules_removal(path: Path) -> dict[str, object]:
    target = resolve_rules_path(path)
    if not target.exists():
        return _absent(path, "global rules file")
    try:
        original = target.read_bytes()
        existing = original.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise HostSetupError(f"global rules could not be read: {path}") from exc
    removed = remove_managed_contract(
        existing, source=str(path), legacy=load_legacy_contract()
    )
    status, backup = atomic_write(
        target, removed.encode("utf-8"), expected_original=original
    )
    return json_result(status, path=str(path), backup=backup)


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
            if _overall(components) == "applied":
                raise HostSetupPartialError(str(exc), components) from exc
            if isinstance(exc, HostSetupError):
                raise
            raise HostSetupError(str(exc)) from exc
    return components


def _overall(components: Mapping[str, object]) -> str:
    applied = any(
        isinstance(value, Mapping) and value.get("status") == "applied"
        for value in components.values()
    )
    return "applied" if applied else "no_op"


def _locked(
    home: Path, label: str, action: Callable[[], dict[str, object]]
) -> dict[str, object]:
    if not home.exists():
        return action()
    lock = FileLock(str(home / ".keepygaga-host-setup.lock"), timeout=30)
    try:
        lock.acquire()
    except (FileLockTimeout, OSError) as exc:
        raise HostSetupError(
            f"{label} setup lock could not be acquired: {exc}"
        ) from exc
    try:
        return action()
    finally:
        lock.release()


def _result(host: str, components: Mapping[str, object]) -> dict[str, object]:
    return json_result(
        _overall(components),
        host=host,
        version=__version__,
        **components,
        restart_required=True,
    )


@dataclass(frozen=True)
class Target:
    """What setup writes; None for uninstall."""

    rendering: Rendering
    root: Path


def _rules_step(path: Path, target: Target | None) -> Callable[[], dict[str, object]]:
    """Validate the rules file now so a corrupt block fails before any write."""
    if target is None:
        if dangling_rules_symlink(path):
            return lambda: json_result(
                "skipped",
                path=str(path),
                reason="rules file is a dangling symlink",
            )
        resolved = resolve_rules_path(path)
        if resolved.exists():
            remove_managed_contract(
                read_utf8(resolved), source=str(path), legacy=load_legacy_contract()
            )
        return lambda: _rules_removal(path)
    planned_rules(path, target.rendering, root=target.root)
    return lambda: write_rules(path, target.rendering, root=target.root, backup=True)


def _json_host(
    spec: JsonHostSpec,
    config_path: Path,
    home: Path,
    target: Target | None,
) -> dict[str, object]:
    def run() -> dict[str, object]:
        mcp_path = spec.mcp_path(home)
        mcp = _mcp_removal_plan(mcp_path)
        legacy = (
            _mcp_removal_plan(spec.legacy_mcp_path(home))
            if spec.legacy_mcp_path is not None
            else None
        )
        settings = _settings_plan(
            spec, home, config_path, target.root if target else None
        )
        rules_path = home / spec.rules_relative
        steps: list[tuple[str, Callable[[], dict[str, object]]]] = [
            ("mcp", lambda: _apply(mcp, "MCP config")),
        ]
        if legacy is not None:
            steps.append(("legacy_mcp", lambda: _apply(legacy, "legacy MCP config")))
        steps.append(("rules", _rules_step(rules_path, target)))
        steps.append(("settings", lambda: _apply(settings, "settings file")))
        return _run_steps(steps)

    return _result(spec.host, _locked(home, spec.host, run))


def _setup_json(
    spec: JsonHostSpec,
    config_path: Path,
    config: KeepygagaConfig,
    host_home: Path | None,
) -> dict[str, object]:
    root = validate_host_source(config_path, config)
    home = _resolve_home(host_home, spec.default_home, spec.host)
    return _json_host(spec, config_path, home, Target(render_block(config), root))


def _uninstall_json(
    spec: JsonHostSpec, config_path: Path, host_home: Path | None
) -> dict[str, object]:
    home = _resolve_home(host_home, spec.default_home, spec.host, create=False)
    return _json_host(spec, config_path, home, None)


def setup_claude_code_host(
    config_path: Path, config: KeepygagaConfig, *, host_home: Path | None = None
) -> dict[str, object]:
    return _setup_json(CLAUDE_CODE, config_path, config, host_home)


def setup_workbuddy_host(
    config_path: Path, config: KeepygagaConfig, *, host_home: Path | None = None
) -> dict[str, object]:
    return _setup_json(WORKBUDDY, config_path, config, host_home)


def setup_antigravity_host(
    config_path: Path, config: KeepygagaConfig, *, host_home: Path | None = None
) -> dict[str, object]:
    return _setup_json(ANTIGRAVITY, config_path, config, host_home)


def uninstall_claude_code_host(
    config_path: Path, config: KeepygagaConfig, *, host_home: Path | None = None
) -> dict[str, object]:
    del config
    return _uninstall_json(CLAUDE_CODE, config_path, host_home)


def uninstall_workbuddy_host(
    config_path: Path, config: KeepygagaConfig, *, host_home: Path | None = None
) -> dict[str, object]:
    del config
    return _uninstall_json(WORKBUDDY, config_path, host_home)


def uninstall_antigravity_host(
    config_path: Path, config: KeepygagaConfig, *, host_home: Path | None = None
) -> dict[str, object]:
    del config
    return _uninstall_json(ANTIGRAVITY, config_path, host_home)


# Grok -------------------------------------------------------------------------------


def _run_grok(
    binary: Path, home: Path, arguments: list[str]
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["HOME"] = str(home.parent)
    try:
        return run_captured(
            [str(binary), *arguments], timeout=30, env=environment, cwd=home.parent
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HostSetupError(f"Grok CLI could not be executed: {exc}") from exc


def _grok_keepygaga_registrations(binary: Path, home: Path) -> int:
    listed = _run_grok(binary, home, ["mcp", "list", "--json"])
    if listed.returncode != 0:
        raise HostSetupError(
            f"Grok MCP registrations could not be read (exit {listed.returncode})"
        )
    try:
        payload = json.loads(listed.stdout)
    except json.JSONDecodeError as exc:
        raise HostSetupError("Grok returned invalid MCP registration JSON") from exc
    if not isinstance(payload, list):
        raise HostSetupError("Grok returned an invalid MCP registration list")
    return sum(
        1
        for item in payload
        if isinstance(item, Mapping)
        and item.get("name") == "keepygaga"
        and item.get("scope") == "user"
    )


def _grok_config_mentions_keepygaga(home: Path) -> bool:
    """Whether Grok's config.toml has a `[mcp_servers.<keepygaga>]` table."""
    path = home / "config.toml"
    ensure_regular_target(path)
    try:
        if not path.exists():
            return False
        loaded = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise HostSetupError(f"Grok config could not be read: {path}") from exc
    servers = loaded.get("mcp_servers")
    return isinstance(servers, Mapping) and any(
        isinstance(name, str) and name.casefold() == "keepygaga" for name in servers
    )


def _grok_binary(grok_binary: Path | None) -> Path:
    selected = grok_binary or (
        Path(found).resolve() if (found := shutil.which("grok")) else None
    )
    if selected is None or not selected.is_file() or not os.access(selected, os.X_OK):
        raise HostSetupError("Grok CLI could not be located")
    return selected


def remove_grok_mcp(home: Path, *, grok_binary: Path | None) -> dict[str, object]:
    """Remove the user-scope `keepygaga` MCP server an earlier release registered."""
    config_file = home / "config.toml"
    if not _grok_config_mentions_keepygaga(home):
        return json_result("no_op", key="keepygaga", path=str(config_file))
    binary = _grok_binary(grok_binary)
    count = _grok_keepygaga_registrations(binary, home)
    if count == 0:
        return json_result("no_op", key="keepygaga", path=str(config_file))
    if count > 1:
        raise HostSetupError("Grok returned duplicate user Keepygaga registrations")
    original = config_file.read_bytes()
    backup = exclusive_backup(config_file, original)
    removed = _run_grok(binary, home, ["mcp", "remove", "--scope", "user", "keepygaga"])
    if removed.returncode != 0:
        raise HostSetupError(f"Grok MCP removal failed (exit {removed.returncode})")
    if _grok_keepygaga_registrations(binary, home):
        raise HostSetupPartialError(
            "Grok accepted the MCP removal but the registration remains",
            {
                "mcp": json_result(
                    "applied", key="keepygaga", verified=False, backup=str(backup)
                )
            },
        )
    return json_result(
        "applied", key="keepygaga", path=str(config_file), backup=str(backup)
    )


def _has_managed_block(path: Path) -> bool:
    try:
        existing = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise HostSetupError(f"could not read Grok global rules: {path}") from exc
    return parse_managed_block(existing, source=str(path)) is not None


def resolve_grok_rules_path(home: Path, *, validate: bool = True) -> Path:
    try:
        by_name = {
            entry.name: entry
            for entry in home.iterdir()
            if entry.name in {"AGENTS.md", "Agents.md"}
        }
    except OSError as exc:
        raise HostSetupError(f"Grok home could not be inspected: {home}") from exc
    if validate:
        for candidate in by_name.values():
            _check_rules_target(candidate)
    title_case = by_name.get("Agents.md")
    upper_case = by_name.get("AGENTS.md")
    if title_case is None and upper_case is None:
        return home / "Agents.md"
    if title_case is None:
        assert upper_case is not None
        return upper_case
    try:
        same_file = upper_case is not None and os.path.samefile(title_case, upper_case)
    except OSError as exc:
        raise HostSetupError("Grok global rules could not be compared") from exc
    if upper_case is None or same_file:
        return title_case
    managed = [
        candidate
        for candidate in (title_case, upper_case)
        if _has_managed_block(candidate)
    ]
    if len(managed) > 1:
        raise HostSetupError("Grok global rules contain duplicate Keepygaga blocks")
    return managed[0] if managed else title_case


_GROK_HOOK_FILES = ("keepygaga.json", "agent-hook-runtime.json")


def _hooks_file_plan(path: Path, fragment: dict[str, Any]) -> FilePlan:
    original, existing = _load_json_object(path)
    if original is None:
        return FilePlan(path, None, None)
    try:
        merged = strip_owned_hooks(existing, fragment)
    except Exception as exc:
        raise HostSetupError(f"Keepygaga rejected host hooks: {exc}") from exc
    return FilePlan(path, original, None if merged == existing else _json_bytes(merged))


def _grok_home(host_home: Path | None, *, create: bool) -> Path:
    home = _resolve_home(host_home, ".grok", "grok", create=create)
    if home.name != ".grok":
        raise HostSetupError(
            "Grok home must be named .grok so its CLI uses the same config"
        )
    return home


def _grok(
    config_path: Path,
    home: Path,
    target: Target | None,
    grok_binary: Path | None,
) -> dict[str, object]:
    def run() -> dict[str, object]:
        if not home.exists():
            skipped = json_result("no_op", reason="Grok home was not found")
            return {"rules": skipped, "mcp": skipped, "hooks": skipped}
        fragment = _hook_fragment("grok", config_path)
        hook_plans = [
            _hooks_file_plan(home / "hooks" / name, fragment)
            for name in _GROK_HOOK_FILES
        ]
        rules_path = resolve_grok_rules_path(home, validate=target is not None)
        steps: list[tuple[str, Callable[[], dict[str, object]]]] = [
            ("mcp", lambda: remove_grok_mcp(home, grok_binary=grok_binary)),
            ("rules", _rules_step(rules_path, target)),
            ("hooks", lambda: _apply(hook_plans[0], "hooks file")),
            ("legacy_hooks", lambda: _apply(hook_plans[1], "legacy hooks file")),
        ]
        return _run_steps(steps)

    return _result("grok", _locked(home, "grok", run))


def setup_grok_host(
    config_path: Path,
    config: KeepygagaConfig,
    *,
    host_home: Path | None = None,
    grok_binary: Path | None = None,
) -> dict[str, object]:
    root = validate_host_source(config_path, config)
    home = _grok_home(host_home, create=True)
    return _grok(config_path, home, Target(render_block(config), root), grok_binary)


def uninstall_grok_host(
    config_path: Path,
    config: KeepygagaConfig,
    *,
    host_home: Path | None = None,
    grok_binary: Path | None = None,
) -> dict[str, object]:
    del config
    return _grok(config_path, _grok_home(host_home, create=False), None, grok_binary)


# Hermes -----------------------------------------------------------------------------


def _remove_hermes_mcp(merged: MutableMapping[str, Any], path: Path) -> bool:
    servers = merged.get("mcp_servers")
    if servers is None:
        return False
    if not isinstance(servers, MutableMapping):
        raise HostSetupError(f"mcp_servers must be a mapping: {path}")
    matching = [
        key
        for key in list(servers)
        if isinstance(key, str) and key.casefold() == "keepygaga"
    ]
    if len(matching) > 1:
        raise HostSetupError(
            f"multiple case-insensitive Keepygaga MCP registrations: {path}"
        )
    if matching:
        servers.pop(matching[0])
    return bool(matching)


def _remove_hermes_hooks(
    merged: MutableMapping[str, Any], fragment: dict[str, Any]
) -> bool:
    before = deepcopy(merged.get("hooks"))
    try:
        stripped = strip_owned_hooks(_plain_data(merged), fragment)
    except Exception as exc:
        raise HostSetupError(f"Keepygaga rejected Hermes hooks: {exc}") from exc
    desired = stripped.get("hooks")
    if before is None and desired in ({}, [], None):
        return False
    changed = _plain_data(before) != _plain_data(desired)
    if changed and desired is None:
        merged.pop("hooks", None)
    elif changed and not _strip_in_place(merged.get("hooks"), desired):
        merged["hooks"] = desired
    return changed


def _strip_in_place(current: Any, desired: Any) -> bool:
    """Delete removed events and entries from the loaded YAML so comments survive.

    Returns False when the change is not a pure deletion; the caller then replaces
    the whole section.
    """
    if not isinstance(current, MutableMapping) or not isinstance(desired, Mapping):
        return False
    if not set(desired) <= set(current):
        return False
    for event in list(current):
        if event not in desired:
            del current[event]
            continue
        if not _strip_entries(current[event], list(desired[event])):
            return False
    return True


def _strip_entries(entries: Any, kept: list[Any]) -> bool:
    if _plain_data(entries) == kept:
        return True
    if not isinstance(entries, list):
        return False
    keep: list[int] = []
    for index, entry in enumerate(entries):
        if len(keep) < len(kept) and _plain_data(entry) == kept[len(keep)]:
            keep.append(index)
    if len(keep) != len(kept):
        return False
    for index in reversed(range(len(entries))):
        if index not in keep:
            del entries[index]
    return True


def _hermes_config_plan(path: Path, config_path: Path) -> FilePlan:
    original, loaded = _load_yaml_object(path)
    if original is None:
        return FilePlan(path, None, None)
    merged = deepcopy(loaded)
    mcp_changed = _remove_hermes_mcp(merged, path)
    hooks_changed = _remove_hermes_hooks(merged, _hook_fragment("hermes", config_path))
    if not mcp_changed and not hooks_changed:
        return FilePlan(path, original, None)
    return FilePlan(path, original, _yaml_bytes(merged))


def _hermes(config_path: Path, home: Path, target: Target | None) -> dict[str, object]:
    def run() -> dict[str, object]:
        plan = _hermes_config_plan(home / "config.yaml", config_path)
        rules_path = home / "SOUL.md"
        return _run_steps(
            [
                ("config", lambda: _apply(plan, "Hermes config")),
                ("rules", _rules_step(rules_path, target)),
            ]
        )

    return _result("hermes", _locked(home, "hermes", run))


def setup_hermes_host(
    config_path: Path, config: KeepygagaConfig, *, host_home: Path | None = None
) -> dict[str, object]:
    root = validate_host_source(config_path, config)
    home = _resolve_home(host_home, ".hermes", "hermes")
    return _hermes(config_path, home, Target(render_block(config), root))


def uninstall_hermes_host(
    config_path: Path, config: KeepygagaConfig, *, host_home: Path | None = None
) -> dict[str, object]:
    del config
    home = _resolve_home(host_home, ".hermes", "hermes", create=False)
    return _hermes(config_path, home, None)


# Shared lookups ---------------------------------------------------------------------


def _default_home(host: str) -> Path | None:
    if host == "codex":
        return codex_home_path()
    home = _resolve_home(None, _DEFAULT_HOMES[host], host, create=False)
    return home if home.is_dir() else None


def host_rules_path(host: str) -> Path | None:
    """The global-rules file sync writes for a host's default home, if it exists."""
    home = _default_home(host)
    if home is None:
        return None
    if host == "codex":
        return resolve_codex_agents_path(home)
    if host == "grok":
        return resolve_grok_rules_path(home)
    if host == "hermes":
        return home / "SOUL.md"
    return home / JSON_HOSTS[host].rules_relative


def host_wiring_current(host: str, config_path: Path, root: Path) -> bool:
    """True when no legacy MCP or Hook remains and Memory Root access is granted."""
    if host == "codex":
        return codex_wiring_current(config_path, root)
    home = _default_home(host)
    if home is None:
        return False
    if host == "grok":
        fragment = _hook_fragment("grok", config_path)
        plans = [
            _hooks_file_plan(home / "hooks" / name, fragment)
            for name in _GROK_HOOK_FILES
        ]
        return not _grok_config_mentions_keepygaga(home) and not any(
            plan.changed for plan in plans
        )
    if host == "hermes":
        return not _hermes_config_plan(home / "config.yaml", config_path).changed
    spec = JSON_HOSTS[host]
    plans = [
        _mcp_removal_plan(spec.mcp_path(home)),
        _settings_plan(spec, home, config_path, root),
    ]
    if spec.legacy_mcp_path is not None:
        plans.append(_mcp_removal_plan(spec.legacy_mcp_path(home)))
    return not any(plan.changed for plan in plans)


def remove_hooks(host: str, config_path: Path) -> dict[str, object]:
    """Strip only Keepygaga-owned Hook commands from a host's default home."""
    if host == "codex":
        return remove_codex_hooks(config_path)
    home = _default_home(host)
    if home is None:
        return json_result("no_op", reason=f"{host} home was not found")

    def run() -> dict[str, object]:
        if host == "hermes":
            path = home / "config.yaml"
            original, loaded = _load_yaml_object(path)
            if original is None:
                return _absent(path, "Hermes config")
            merged = deepcopy(loaded)
            changed = _remove_hermes_hooks(
                merged, _hook_fragment("hermes", config_path)
            )
            return _apply(
                FilePlan(path, original, _yaml_bytes(merged) if changed else None),
                "Hermes config",
            )
        if host == "grok":
            fragment = _hook_fragment("grok", config_path)
            paths = [home / "hooks" / name for name in _GROK_HOOK_FILES]
        else:
            spec = JSON_HOSTS[host]
            fragment = _hook_fragment(spec.hook_fragment, config_path)
            paths = [home / spec.hook_relative]
        files = {
            str(path): _apply(_hooks_file_plan(path, fragment), "hooks file")
            for path in paths
        }
        return json_result(_overall(files), files=files)

    return _locked(home, host, run)
