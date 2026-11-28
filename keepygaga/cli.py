from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path


@dataclass(frozen=True)
class HostCliSpec:
    module: str
    setup: str
    uninstall: str
    options: frozenset[str]


_HOST_SPECS = {
    "codex": HostCliSpec(
        "keepygaga.host_setup",
        "setup_codex_host",
        "uninstall_codex_host",
        frozenset({"codex_home", "codex_binary"}),
    ),
    "claude-code": HostCliSpec(
        "keepygaga.host_adapters",
        "setup_claude_code_host",
        "uninstall_claude_code_host",
        frozenset({"host_home"}),
    ),
    "workbuddy": HostCliSpec(
        "keepygaga.host_adapters",
        "setup_workbuddy_host",
        "uninstall_workbuddy_host",
        frozenset({"host_home"}),
    ),
    "grok": HostCliSpec(
        "keepygaga.host_adapters",
        "setup_grok_host",
        "uninstall_grok_host",
        frozenset({"host_home", "grok_binary"}),
    ),
    "hermes": HostCliSpec(
        "keepygaga.host_adapters",
        "setup_hermes_host",
        "uninstall_hermes_host",
        frozenset({"host_home"}),
    ),
    "antigravity": HostCliSpec(
        "keepygaga.host_adapters",
        "setup_antigravity_host",
        "uninstall_antigravity_host",
        frozenset({"host_home"}),
    ),
}
_HOSTS = tuple(_HOST_SPECS)
_OPTION_FLAGS = {
    "codex_home": "--codex-home",
    "codex_binary": "--codex-binary",
    "host_home": "--host-home",
    "grok_binary": "--grok-binary",
}


def _validate_host_options(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> None:
    invalid = sorted(
        _OPTION_FLAGS[name]
        for name in _OPTION_FLAGS.keys() - _HOST_SPECS[args.host].options
        if getattr(args, name) is not None
    )
    if invalid:
        parser.error(f"{args.host} does not accept: {', '.join(invalid)}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="keepygaga",
        description="Run a Keepygaga core-memory maintenance command.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="configuration path (overrides KEEPYGAGA_CONFIG)",
    )
    commands = parser.add_subparsers(dest="command")

    install = commands.add_parser("install")
    install.add_argument("--host", action="append", choices=_HOSTS, dest="hosts")
    install.add_argument("--memory-root", type=Path)
    install.add_argument("--yes", action="store_true")

    status = commands.add_parser("status")
    status.add_argument("--latest-version")
    status.add_argument("--host", choices=_HOSTS)

    repair = commands.add_parser("repair")
    repair.add_argument("--yes", action="store_true")

    upgrade = commands.add_parser("upgrade")
    upgrade.add_argument("--yes", action="store_true")

    uninstall = commands.add_parser("uninstall")
    uninstall.add_argument("--host", action="append", choices=_HOSTS, dest="hosts")
    uninstall.add_argument("--yes", action="store_true")

    commands.add_parser("sync", help="write the managed block into recorded hosts")
    commands.add_parser("check", help="report Memory Root format problems")

    doctor = commands.add_parser("doctor")
    doctor.add_argument("--json", action="store_true")

    memory = commands.add_parser("memory")
    memory_commands = memory.add_subparsers(dest="memory_command", required=True)
    memory_commands.add_parser("init")

    host = commands.add_parser("host")
    host_commands = host.add_subparsers(dest="host_command", required=True)
    for command_name in ("setup", "uninstall"):
        command = host_commands.add_parser(command_name)
        command.add_argument("host", choices=_HOSTS)
        for destination, flag in _OPTION_FLAGS.items():
            command.add_argument(flag, dest=destination, type=Path)

    return parser


def _print(payload: Mapping[str, object]) -> None:
    with suppress(AttributeError, OSError):
        assert isinstance(sys.stdout, TextIOWrapper)
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _interactive_hosts() -> list[str]:
    detected = [
        host
        for host, path in {
            "codex": Path.home() / ".codex",
            "claude-code": Path.home() / ".claude",
            "workbuddy": Path.home() / ".workbuddy",
            "grok": Path.home() / ".grok",
            "hermes": Path.home() / ".hermes",
            "antigravity": Path.home() / ".gemini",
        }.items()
        if path.exists()
    ]
    suggestions = detected or list(_HOSTS)
    print("Detected or available Agents:")
    for index, host in enumerate(suggestions, start=1):
        print(f"  {index}. {host}")
    raw = input("Select Agents by number, separated with commas: ").strip()
    try:
        selected = [suggestions[int(item.strip()) - 1] for item in raw.split(",")]
    except (ValueError, IndexError) as exc:
        raise ValueError("invalid Agent selection") from exc
    return list(dict.fromkeys(selected))


def _configured_memory_root(config_path: Path) -> Path | None:
    from keepygaga.config import load_config

    try:
        configured = load_config(config_path)
    except Exception as exc:
        raise ValueError(f"configuration could not be loaded: {exc}") from exc
    if not configured.memory.root.strip():
        return None
    return Path(configured.memory.root).expanduser().resolve()


def _interactive_memory_root(default: Path) -> Path:
    raw = input(f"Memory Root [{default}]: ").strip()
    return Path(raw).expanduser().resolve() if raw else default


def _install_payload(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    config_path: Path,
) -> Mapping[str, object]:
    from keepygaga import installer

    interactive = not args.yes and sys.stdin.isatty()
    if not args.yes and not interactive:
        parser.error("non-interactive install requires --yes and explicit --host")
    if not interactive and not args.hosts:
        parser.error("non-interactive install requires explicit --host")
    configured_root = _configured_memory_root(config_path)
    if args.memory_root:
        memory_root = args.memory_root.expanduser().resolve()
    elif configured_root is not None:
        memory_root = configured_root
        if interactive:
            print(f"Using configured Memory Root: {memory_root}")
    elif interactive:
        memory_root = _interactive_memory_root(
            installer.default_memory_root().resolve()
        )
    else:
        memory_root = installer.default_memory_root().resolve()
    hosts = args.hosts or (_interactive_hosts() if interactive else [])
    return installer.install(config_path, memory_root, hosts)


def _installer_payload(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    config_path: Path,
) -> Mapping[str, object]:
    from keepygaga import installer

    if args.command == "install":
        return _install_payload(args, parser, config_path)
    if args.command == "status":
        return installer.status(
            config_path,
            latest_version=args.latest_version,
            host=args.host,
        )
    if args.command == "repair":
        if not args.yes:
            parser.error("repair requires --yes")
        return installer.repair(config_path)
    if args.command == "upgrade":
        return installer.upgrade(config_path, apply=args.yes)
    if not args.yes:
        parser.error("uninstall requires --yes")
    return installer.uninstall(config_path, args.hosts or [])


def _run_installer_command(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    config_path: Path,
) -> int:
    from keepygaga.host_common import HostSetupError, HostSetupPartialError

    try:
        payload = _installer_payload(args, parser, config_path)
    except HostSetupPartialError as exc:
        _print(
            {
                "status": "partial_commit",
                "message": str(exc),
                "components": exc.components,
            }
        )
        return 1
    except (HostSetupError, ValueError) as exc:
        _print({"status": "invalid_source", "message": str(exc)})
        return 1
    _print(payload)
    failed = payload.get("status") in {
        "error",
        "manual_review",
        "partial_commit",
    } or any(
        isinstance(part, Mapping) and part.get("status") == "error"
        for part in (payload.get("sync"), payload.get("watcher"))
    )
    return 1 if failed else 0


def _configured_root(config_path: Path) -> Path | None:
    config = _load_command_config(config_path)
    if config is None:
        return None
    if not config.memory.root.strip():
        _print({"status": "invalid_source", "message": "memory.root is not configured"})
        return None
    return Path(config.memory.root).expanduser().resolve()


def _run_sync_command(config_path: Path) -> int:
    from keepygaga.host_common import HostSetupError
    from keepygaga.sync import sync_hosts

    try:
        payload = sync_hosts(config_path)
    except (HostSetupError, ValueError) as exc:
        _print({"status": "invalid_source", "message": str(exc)})
        return 1
    _print(payload)
    return 1 if payload["status"] == "error" else 0


def _run_check_command(config_path: Path) -> int:
    from keepygaga.pages import check_memory

    root = _configured_root(config_path)
    if root is None:
        return 1
    payload = check_memory(root)
    _print(payload)
    return 1 if payload["status"] == "error" else 0


def _load_command_config(config_path: Path):
    from keepygaga.config import load_config

    try:
        return load_config(config_path)
    except Exception as exc:
        _print(
            {
                "status": "invalid_source",
                "message": f"configuration could not be loaded: {exc}",
            }
        )
        return None


def _run_memory_command(config_path: Path) -> int:
    from keepygaga.memory_init import initialize_memory_tree

    root = _configured_root(config_path)
    if root is None:
        return 1
    payload = initialize_memory_tree(root)
    _print(payload)
    return 0 if payload["status"] in {"applied", "no_op"} else 1


def _run_host_command(args: argparse.Namespace, config_path: Path) -> int:
    from keepygaga.host_common import HostSetupError, HostSetupPartialError

    config = _load_command_config(config_path)
    if config is None:
        return 1
    try:
        spec = _HOST_SPECS[args.host]
        selected = getattr(
            importlib.import_module(spec.module),
            spec.setup if args.host_command == "setup" else spec.uninstall,
        )
        options = {name: getattr(args, name) for name in spec.options}
        payload = selected(config_path, config, **options)
    except HostSetupPartialError as exc:
        _print(
            {
                "status": "partial_commit",
                "message": str(exc),
                "components": exc.components,
            }
        )
        return 1
    except HostSetupError as exc:
        _print({"status": "invalid_source", "message": str(exc)})
        return 1
    _print(payload)
    return 0


def _demote_host_pythonpath() -> None:
    """Agents may run sync with their PYTHONPATH; its packages must not replace ours.

    Moved behind them rather than dropped, since a host path may also be this tool's own.
    """

    def normal(path: str) -> str:
        return os.path.normcase(os.path.abspath(path))

    host_paths = {
        normal(path)
        for path in os.environ.get("PYTHONPATH", "").split(os.pathsep)
        if path
    }
    sys.path.sort(key=lambda path: normal(path) in host_paths)


def main(argv: list[str] | None = None) -> int:
    _demote_host_pythonpath()
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "host" and args.host_command in {"setup", "uninstall"}:
        _validate_host_options(args, parser)
    explicit_config = args.config.expanduser().resolve() if args.config else None
    from keepygaga.config import resolve_config_path

    config_path = resolve_config_path(explicit_config)

    if args.command in {"install", "status", "repair", "upgrade", "uninstall"}:
        return _run_installer_command(args, parser, config_path)

    if args.command == "doctor":
        from keepygaga.diagnostics import run_doctor

        payload = run_doctor(config_path)
        _print(payload)
        return 1 if payload["status"] == "error" else 0

    if args.command == "sync":
        return _run_sync_command(config_path)
    if args.command == "check":
        return _run_check_command(config_path)
    if args.command == "memory" and args.memory_command == "init":
        return _run_memory_command(config_path)

    if args.command == "host" and args.host_command in {"setup", "uninstall"}:
        return _run_host_command(args, config_path)

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
