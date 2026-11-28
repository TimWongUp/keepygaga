from __future__ import annotations

import importlib.metadata
import os
import stat
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from keepygaga.config import PROJECT_ROOT, KeepygagaConfig
from keepygaga.version import CONTRACT_VERSION

START_MARKER = "<!-- KEEPYGAGA:START -->"
END_MARKER = "<!-- KEEPYGAGA:END -->"
VERSION_PREFIX = "<!-- KEEPYGAGA:CONTRACT:"
CONTRACT_RELATIVE_PATH = Path("docs/agent-contract.md")
LEGACY_CONTRACT_RELATIVE_PATH = Path("docs/legacy-agent-contract-v0.md")
EXPECTED_ANY = object()


class DuplicateJsonKeyError(ValueError):
    pass


def unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    loaded: dict[str, Any] = {}
    for key, value in pairs:
        if key in loaded:
            raise DuplicateJsonKeyError(key)
        loaded[key] = value
    return loaded


class HostSetupError(RuntimeError):
    pass


class HostSetupPartialError(HostSetupError):
    def __init__(self, message: str, components: Mapping[str, object]) -> None:
        super().__init__(message)
        self.components = dict(components)


@dataclass(frozen=True)
class ManagedBlock:
    start: int
    end: int
    text: str


def json_result(status: str, **values: object) -> dict[str, object]:
    return {"status": status, **values}


def validate_host_source(config_path: Path, config: KeepygagaConfig) -> Path:
    """Host setup needs only a configured, initialized Memory Root; format is advisory."""
    del config_path
    if not config.memory.root.strip():
        raise HostSetupError("memory.root is not configured")
    root = Path(config.memory.root).expanduser().resolve()
    if not root.is_dir():
        raise HostSetupError(f"Memory Root is not initialized: {root}")
    return root


def _contract_path() -> Path:
    source_path = PROJECT_ROOT / CONTRACT_RELATIVE_PATH
    if source_path.is_file():
        return source_path

    try:
        files = importlib.metadata.files("keepygaga") or ()
    except importlib.metadata.PackageNotFoundError as exc:
        raise HostSetupError("installed Agent Contract could not be located") from exc
    for entry in files:
        normalized = entry.as_posix()
        if normalized.endswith("share/keepygaga/agent-contract.md"):
            located = Path(entry.locate()).resolve()
            if located.is_file():
                return located
    raise HostSetupError("installed Agent Contract could not be located")


def _legacy_contract_path() -> Path:
    source_path = PROJECT_ROOT / LEGACY_CONTRACT_RELATIVE_PATH
    if source_path.is_file():
        return source_path
    try:
        files = importlib.metadata.files("keepygaga") or ()
    except importlib.metadata.PackageNotFoundError as exc:
        raise HostSetupError(
            "installed legacy Agent Contract could not be located"
        ) from exc
    for entry in files:
        if entry.as_posix().endswith("share/keepygaga/legacy-agent-contract-v0.md"):
            located = Path(entry.locate()).resolve()
            if located.is_file():
                return located
    raise HostSetupError("installed legacy Agent Contract could not be located")


def _line_ranges(text: str) -> list[tuple[int, int, str]]:
    ranges: list[tuple[int, int, str]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        end = offset + len(line)
        ranges.append((offset, end, line.rstrip("\r\n")))
        offset = end
    if offset < len(text):
        ranges.append((offset, len(text), text[offset:]))
    return ranges


def parse_managed_block(text: str, *, source: str) -> ManagedBlock | None:
    starts: list[tuple[int, int]] = []
    ends: list[tuple[int, int]] = []
    active = False
    for start, end, line in _line_ranges(text):
        if line == START_MARKER:
            if active:
                raise HostSetupError(f"{source} has nested Keepygaga start markers")
            active = True
            starts.append((start, end))
        elif line == END_MARKER:
            if not active:
                raise HostSetupError(f"{source} has an unmatched Keepygaga end marker")
            active = False
            ends.append((start, end))
    if active:
        raise HostSetupError(f"{source} has an unmatched Keepygaga start marker")
    if len(starts) != len(ends):
        raise HostSetupError(f"{source} has corrupt Keepygaga markers")
    if len(starts) > 1:
        raise HostSetupError(f"{source} has duplicate Keepygaga managed blocks")
    if not starts:
        return None
    block_start = starts[0][0]
    block_end = ends[0][1]
    return ManagedBlock(block_start, block_end, text[block_start:block_end])


def load_agent_contract(path: Path | None = None) -> str:
    """Return the packaged Contract source, starting with its version line."""
    contract_path = (path or _contract_path()).resolve()
    try:
        text = contract_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise HostSetupError(
            f"Agent Contract could not be read: {contract_path}"
        ) from exc
    text = text.replace("\r\n", "\n")
    version_line = f"{VERSION_PREFIX}{CONTRACT_VERSION} -->"
    lines = text.splitlines()
    if not lines or lines[0] != version_line or lines.count(version_line) != 1:
        raise HostSetupError(
            f"Agent Contract must start with contract version {CONTRACT_VERSION}"
        )
    if START_MARKER in text or END_MARKER in text:
        raise HostSetupError("Agent Contract source must not contain block markers")
    return text.rstrip("\n") + "\n"


def load_legacy_contract(path: Path | None = None) -> str:
    legacy_path = (path or _legacy_contract_path()).resolve()
    try:
        legacy = legacy_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise HostSetupError(
            f"legacy Agent Contract could not be read: {legacy_path}"
        ) from exc
    if START_MARKER in legacy or END_MARKER in legacy:
        raise HostSetupError("legacy Agent Contract must not contain managed markers")
    return legacy


def _legacy_ranges(existing: str, legacy: str) -> list[tuple[int, int]]:
    variants = {legacy, legacy.rstrip("\n"), legacy.replace("\n", "\r\n")}
    candidates: set[tuple[int, int]] = set()
    for variant in variants:
        if not variant:
            continue
        offset = 0
        while True:
            start = existing.find(variant, offset)
            if start < 0:
                break
            candidates.add((start, start + len(variant)))
            offset = start + len(variant)
    ranges: list[tuple[int, int]] = []
    for candidate in sorted(
        candidates, key=lambda item: (item[0], -(item[1] - item[0]))
    ):
        if any(
            candidate[0] >= accepted[0] and candidate[1] <= accepted[1]
            for accepted in ranges
        ):
            continue
        ranges.append(candidate)
    return sorted(ranges)


def merge_managed_contract(
    existing: str,
    canonical: str,
    *,
    source: str,
    legacy: str | None = None,
) -> str:
    current = parse_managed_block(existing, source=source)
    if current is not None:
        return existing[: current.start] + canonical + existing[current.end :]
    if legacy is not None:
        matches = _legacy_ranges(existing, legacy)
        if len(matches) > 1:
            raise HostSetupError(f"{source} has duplicate unmanaged legacy contracts")
        if matches:
            start, end = matches[0]
            return existing[:start] + canonical + existing[end:]
        if "# Keepygaga Agent Contract" in existing:
            raise HostSetupError(
                f"{source} has a modified unmanaged legacy contract; migrate it manually"
            )
    if not existing:
        return canonical
    separator = "" if existing.endswith(("\n", "\r")) else "\n"
    return f"{existing}{separator}\n{canonical}"


def remove_managed_contract(
    existing: str,
    *,
    source: str,
    legacy: str | None = None,
) -> str:
    current = parse_managed_block(existing, source=source)
    if current is not None:
        removed = existing[: current.start] + existing[current.end :]
        if legacy is not None:
            leftover = _legacy_ranges(removed, legacy)
            if leftover:
                raise HostSetupError(
                    f"{source} still contains an unmanaged legacy contract"
                )
            if "# Keepygaga Agent Contract" in removed:
                raise HostSetupError(
                    f"{source} has a modified unmanaged legacy contract; migrate it manually"
                )
        return removed
    if legacy is not None:
        matches = _legacy_ranges(existing, legacy)
        if len(matches) > 1:
            raise HostSetupError(f"{source} has duplicate unmanaged legacy contracts")
        if matches:
            start, end = matches[0]
            return existing[:start] + existing[end:]
        if "# Keepygaga Agent Contract" in existing:
            raise HostSetupError(
                f"{source} has a modified unmanaged legacy contract; migrate it manually"
            )
    return existing


def _is_junction(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    return bool(callable(is_junction) and is_junction())


def ensure_regular_target(path: Path) -> None:
    try:
        if path.is_symlink():
            raise HostSetupError(f"refusing symlink target: {path}")
        if _is_junction(path):
            raise HostSetupError(f"refusing junction target: {path}")
        if path.exists() and not path.is_file():
            raise HostSetupError(f"target is not a regular file: {path}")
    except OSError as exc:
        raise HostSetupError(f"target could not be inspected: {path}") from exc


def dangling_rules_symlink(path: Path) -> bool:
    """True when the rules file itself is a symlink and its target does not exist.

    Setup and sync keep refusing this through ``resolve_rules_path``. Uninstall
    treats it as nothing to remove. A symlink parent is still refused here.
    ``realpath`` has already removed symlink components from a resolved target,
    so callers do not inspect that target's parents again.
    """
    ensure_safe_parent(path)
    try:
        if _is_junction(path) or not path.is_symlink():
            return False
        return not Path(os.path.realpath(path)).exists()
    except OSError as exc:
        raise HostSetupError(f"target could not be inspected: {path}") from exc


def resolve_rules_path(path: Path) -> Path:
    """Return the regular file a global-rules read or replacement must use.

    People symlink ``CLAUDE.md``, ``AGENTS.md``, ``SOUL.md``, and
    ``CODEBUDDY.md`` so several config directories share one file. Follow that
    link once with ``realpath`` and leave the symlink itself in place. Config
    files keep calling ``ensure_regular_target`` and still refuse links.
    A dangling link, or a link to a directory or special file, is refused.
    A missing path that is not a link is allowed when its parent is a real
    directory.
    """
    ensure_safe_parent(path)
    try:
        if _is_junction(path):
            raise HostSetupError(f"refusing junction target: {path}")
        if path.is_symlink():
            resolved = Path(os.path.realpath(path))
            if not resolved.exists():
                raise HostSetupError(f"refusing dangling symlink: {path}")
            if resolved.is_dir():
                raise HostSetupError(f"refusing directory target: {path}")
            ensure_regular_target(resolved)
            return resolved
        if not path.exists() and not path.parent.is_dir():
            raise HostSetupError(f"rules parent is not a directory: {path.parent}")
        ensure_regular_target(path)
    except OSError as exc:
        raise HostSetupError(f"target could not be inspected: {path}") from exc
    return path


def ensure_safe_parent(path: Path) -> None:
    current = path.parent
    while current != current.parent:
        try:
            if current.is_symlink():
                raise HostSetupError(f"refusing symlink parent: {current}")
            is_junction = getattr(current, "is_junction", None)
            if callable(is_junction) and is_junction():
                raise HostSetupError(f"refusing junction parent: {current}")
        except OSError as exc:
            raise HostSetupError(f"parent could not be inspected: {current}") from exc
        current = current.parent


def exclusive_backup(path: Path, original: bytes) -> Path:
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.name}.keepygaga-backup-{index}")
        try:
            descriptor = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(original)
                handle.flush()
                os.fsync(handle.fileno())
            if candidate.read_bytes() != original:
                raise HostSetupError(f"backup verification failed: {candidate}")
            return candidate
        except Exception:
            candidate.unlink(missing_ok=True)
            raise
    raise HostSetupError(f"could not allocate a backup path for {path}")


def atomic_write(
    path: Path,
    content: bytes,
    *,
    expected_original: bytes | None | object = EXPECTED_ANY,
    backup: bool = True,
) -> tuple[str, str | None]:
    ensure_safe_parent(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ensure_safe_parent(path)
    ensure_regular_target(path)
    original = path.read_bytes() if path.exists() else None
    if expected_original is not EXPECTED_ANY and original != expected_original:
        raise HostSetupError(f"write conflict while updating {path}")
    if original == content:
        return "no_op", None

    backup_path = (
        exclusive_backup(path, original) if backup and original is not None else None
    )
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.keepygaga-", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        ensure_regular_target(path)
        live = path.read_bytes() if path.exists() else None
        if live != original:
            raise HostSetupError(f"write conflict while updating {path}")
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return "applied", str(backup_path) if backup_path else None


def read_utf8(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8") if path.exists() else ""
    except (OSError, UnicodeError) as exc:
        raise HostSetupError(f"could not read UTF-8 file: {path}") from exc


def run_captured(
    command: Sequence[str] | str,
    *,
    timeout: float,
    env: Mapping[str, str] | None = None,
    cwd: Path | str | None = None,
    input: str | None = None,
    executable: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=None if env is None else dict(env),
        cwd=cwd,
        input=input,
        executable=executable,
    )


def captured_output(
    completed: subprocess.CompletedProcess[str],
    *,
    limit: int | None = None,
) -> str:
    text = (completed.stderr or "").strip() or (completed.stdout or "").strip()
    return text if limit is None else text[:limit]


def captured_streams(completed: subprocess.CompletedProcess[str]) -> str:
    return f"{completed.stderr or ''}\n{completed.stdout or ''}"
