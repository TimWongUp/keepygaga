from __future__ import annotations

import os
from pathlib import Path

from keepygaga.pages import default_page
from keepygaga.paths import DYNAMIC_DIRS, FIXED_PATHS

PRIVATE_DIRECTORY_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _make_directory(target: Path, created: list[Path]) -> None:
    if _is_link(target) or (target.exists() and not target.is_dir()):
        raise ValueError(f"memory path must be a real directory: {target}")
    if target.exists():
        return
    missing = [target, *(parent for parent in target.parents if not parent.exists())]
    for directory in reversed(missing):
        directory.mkdir(mode=PRIVATE_DIRECTORY_MODE)
        created.append(directory)


def _create_page(target: Path, text: str) -> bool:
    if _is_link(target):
        raise ValueError(f"memory page must not be a symlink: {target}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags, PRIVATE_FILE_MODE)
    except FileExistsError:
        if not target.is_file():
            raise ValueError(f"memory page must be a regular file: {target}") from None
        return False
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return True


def initialize_memory_tree(root: Path) -> dict[str, object]:
    """Create Memory Root, its scope directories, and missing fixed pages only."""
    root = Path(os.path.abspath(root.expanduser()))
    created_directories: list[Path] = []
    created_files: list[Path] = []
    try:
        _make_directory(root, created_directories)
        for scope in DYNAMIC_DIRS:
            _make_directory(root / scope, created_directories)
        for relative in FIXED_PATHS:
            if _create_page(root / relative, default_page(relative)):
                created_files.append(root / relative)
    except (OSError, ValueError) as exc:
        return {
            "status": (
                "partial_commit"
                if created_directories or created_files
                else "invalid_source"
            ),
            "message": f"{type(exc).__name__}: {exc}",
            "files": [str(path) for path in created_files],
            "directories": [str(path) for path in created_directories],
        }
    return {
        "status": "applied" if created_directories or created_files else "no_op",
        "files": [str(path) for path in created_files],
        "directories": [str(path) for path in created_directories],
    }
