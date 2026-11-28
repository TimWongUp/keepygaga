"""Ownership-aware removal of Hook commands that earlier Keepygaga releases installed.

Keepygaga no longer ships Hooks. Setup, repair, and uninstall still strip the owned
commands of earlier releases and leave every unrelated Hook untouched.
"""

from __future__ import annotations

import os
import shlex
import sys
import warnings
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal

FRAGMENT_SCHEMA = "keepygaga-hook-fragment-v1"

_REMOVE = object()
_SHELL_CONTROL_CHARACTERS = frozenset("();<>|&")


class HookFragmentError(ValueError):
    pass


class MixedHookCommandWarning(UserWarning):
    """A Keepygaga-owned hook command is combined with other shell commands."""


def _valid_token_sets(value: object, *, length: int | None = None) -> bool:
    return isinstance(value, list) and all(
        isinstance(tokens, list)
        and tokens
        and (length is None or len(tokens) == length)
        and all(isinstance(token, str) and token for token in tokens)
        for tokens in value
    )


def _validate_ownership(fragment: dict[str, Any]) -> None:
    markers = fragment.get("owned_command_markers")
    if not isinstance(markers, list) or not all(
        isinstance(marker, str) and marker for marker in markers
    ):
        raise HookFragmentError("owned command markers are invalid")
    token_sets = fragment.get("owned_command_token_sets", [])
    if not _valid_token_sets(token_sets):
        raise HookFragmentError("owned command token sets are invalid")
    suffix_sets = fragment.get("owned_command_suffix_token_sets", [])
    if not _valid_token_sets(suffix_sets):
        raise HookFragmentError("owned command suffix token sets are invalid")
    signatures = fragment.get("owned_command_signatures", [])
    if not _valid_token_sets(signatures, length=4):
        raise HookFragmentError("owned command signatures are invalid")
    if not markers and not token_sets and not suffix_sets and not signatures:
        raise HookFragmentError("fragment must declare owned commands")


def _validate_fragment(fragment: dict[str, Any]) -> None:
    if fragment.get("schema") != FRAGMENT_SCHEMA:
        raise HookFragmentError("unsupported hook fragment schema")
    if not isinstance(fragment.get("host"), str):
        raise HookFragmentError("fragment host must be a string")
    target = fragment.get("merge_target")
    if not isinstance(target, str) or not target:
        raise HookFragmentError("merge_target must be a non-empty string")
    required = fragment.get("required_top_level", {})
    if not isinstance(required, dict) or target in required:
        raise HookFragmentError("required_top_level is invalid")
    _validate_ownership(fragment)
    payload = fragment.get("payload")
    if not isinstance(payload, dict) or not all(
        isinstance(event, str) and isinstance(entries, list)
        for event, entries in payload.items()
    ):
        raise HookFragmentError("fragment payload must map events to lists")


def _has_owned_command(
    value: dict[str, Any],
    markers: tuple[str, ...],
    token_sets: tuple[tuple[str, ...], ...],
    suffix_sets: tuple[tuple[str, ...], ...],
    signatures: tuple[tuple[str, str, str, str], ...],
) -> Literal["owned", "mixed"] | None:
    command = value.get("command")
    if not isinstance(command, str):
        return None
    if not _matches_owned_command(
        command, markers, token_sets, suffix_sets, signatures
    ):
        return None
    return "mixed" if _has_shell_control(command) else "owned"


def _has_shell_control(command: str) -> bool:
    if any(marker in command for marker in ("\n", "\r", "`", "$(")):
        return True
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    if sys.platform == "win32":
        # cmd does not use single quotes or backslashes to escape operators.
        lexer.quotes = '"'
        lexer.escape = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return True
    return any(token and set(token) <= _SHELL_CONTROL_CHARACTERS for token in tokens)


def _matches_owned_command(
    command: str,
    markers: tuple[str, ...],
    token_sets: tuple[tuple[str, ...], ...],
    suffix_sets: tuple[tuple[str, ...], ...],
    signatures: tuple[tuple[str, str, str, str], ...],
) -> bool:
    normalized = command.replace("\\", "/")
    if any(marker in normalized for marker in markers):
        return True
    parsed_candidates: list[list[str]] = []
    for posix in (True, False):
        try:
            parsed = shlex.split(normalized, posix=posix)
        except ValueError:
            continue
        parsed_candidates.append(
            [
                token[1:-1] if token.startswith('"') and token.endswith('"') else token
                for token in parsed
            ]
        )
    exact_match = any(
        any(
            candidate[index : index + len(tokens)] == list(tokens)
            for index in range(len(candidate) - len(tokens) + 1)
        )
        for tokens in token_sets
        for candidate in parsed_candidates
    )
    suffix_match = any(
        any(
            candidate[index].endswith(tokens[0])
            and candidate[index + 1 : index + len(tokens)] == list(tokens[1:])
            for index in range(len(candidate) - len(tokens) + 1)
        )
        for tokens in suffix_sets
        for candidate in parsed_candidates
    )
    signature_match = False
    for executable, action, owner, host in signatures:
        for candidate in parsed_candidates:
            if (
                not candidate
                or candidate[0].rsplit("/", 1)[-1].lower() != executable.lower()
            ):
                continue
            arguments = (
                candidate[3:] if candidate[1:2] == ["--config"] else candidate[1:]
            )
            if arguments[:6] == ["hook", "run", action, owner, "--host", host]:
                signature_match = True
                break
        if signature_match:
            break
    return exact_match or suffix_match or signature_match


def _strip_owned(
    value: Any,
    markers: tuple[str, ...],
    token_sets: tuple[tuple[str, ...], ...],
    suffix_sets: tuple[tuple[str, ...], ...],
    signatures: tuple[tuple[str, str, str, str], ...],
) -> Any:
    if isinstance(value, dict):
        ownership = _has_owned_command(
            value, markers, token_sets, suffix_sets, signatures
        )
        if ownership == "owned":
            return _REMOVE
        if ownership == "mixed":
            warnings.warn(
                "kept a hook command that combines a Keepygaga command with other "
                f"shell commands; review it manually: {value['command']!r}",
                MixedHookCommandWarning,
                stacklevel=2,
            )
        cleaned: dict[str, Any] = {}
        for key, nested in value.items():
            result = _strip_owned(nested, markers, token_sets, suffix_sets, signatures)
            if result is not _REMOVE:
                cleaned[key] = result
        if "hooks" in value and not cleaned.get("hooks"):
            return _REMOVE
        return cleaned
    if isinstance(value, list):
        return [
            result
            for nested in value
            if (
                result := _strip_owned(
                    nested, markers, token_sets, suffix_sets, signatures
                )
            )
            is not _REMOVE
        ]
    return value


def merge_hook_fragment(
    existing: dict[str, Any], fragment: dict[str, Any]
) -> dict[str, Any]:
    _validate_fragment(fragment)
    merged = deepcopy(existing)
    for key, value in fragment.get("required_top_level", {}).items():
        if key in merged and merged[key] != value:
            raise HookFragmentError(
                f"live top-level field {key!r} does not match required value"
            )
        merged.setdefault(key, deepcopy(value))

    target = fragment["merge_target"]
    current = merged.get(target, {})
    if not isinstance(current, dict):
        raise HookFragmentError(f"live target {target!r} must be an object")
    markers = tuple(
        marker.replace("\\", "/") for marker in fragment["owned_command_markers"]
    )
    token_sets = tuple(
        tuple(token.replace("\\", "/") for token in tokens)
        for tokens in fragment.get("owned_command_token_sets", [])
    )
    suffix_sets = tuple(
        tuple(token.replace("\\", "/") for token in tokens)
        for tokens in fragment.get("owned_command_suffix_token_sets", [])
    )
    signatures = tuple(
        tuple(token.replace("\\", "/") for token in signature)
        for signature in fragment.get("owned_command_signatures", [])
    )
    cleaned = _strip_owned(current, markers, token_sets, suffix_sets, signatures)
    if cleaned is _REMOVE or not isinstance(cleaned, dict):
        cleaned = {}
    cleaned = {
        event: entries for event, entries in cleaned.items() if entries not in ([], {})
    }
    for event, entries in fragment["payload"].items():
        desired = deepcopy(entries)
        existing_entries = cleaned.get(event)
        if existing_entries is None:
            cleaned[event] = desired
        elif isinstance(existing_entries, list):
            existing_entries.extend(desired)
        else:
            raise HookFragmentError(f"live event {event!r} must be a list")
    merged[target] = cleaned
    return merged


OWNER = "keepygaga-hook-v1"
HOOK_ACTIONS = ("context", "route", "closeout")
_HOOK_SCRIPTS = ("context_hook.py", "memory_route_hook.py", "closeout_hook.py")
LEGACY_HOOK_RELATIVE_ROOTS = (
    Path("Code/agent-hook-runtime/hooks"),
    Path(".codex/hooks"),
    Path(".claude/hooks"),
    Path(".workbuddy/hooks"),
    Path(".gemini/config/hooks"),
)
_PLATFORMS = {
    "codex": "codex",
    "claude": "claude",
    "workbuddy": "workbuddy",
    "grok": "grok",
    "hermes": "hermes",
    "antigravity": "agy_cli",
}


def strip_fragment(
    host: str, *, launcher: Path | None, config_path: Path
) -> dict[str, Any]:
    """Describe every Hook command an earlier release owned on this host."""
    platform = _PLATFORMS.get(host)
    if platform is None:
        raise ValueError(f"unsupported Keepygaga hook host: {host}")
    token_sets: list[list[str]] = []
    executable_names = {"keepygaga", "keepygaga.exe"}
    if launcher is not None:
        executable_names.add(launcher.name)
        variants = {(launcher.as_posix(), config_path.as_posix())}
        if os.name == "nt":
            variants.add((str(launcher), str(config_path)))
        token_sets.extend(
            [command, "--config", config, "hook", "run", action]
            for command, config in sorted(variants)
            for action in HOOK_ACTIONS
        )
    home = Path.home()
    token_sets.extend(
        [str(home / root / script), platform]
        for root in LEGACY_HOOK_RELATIVE_ROOTS
        for script in _HOOK_SCRIPTS
    )
    return {
        "schema": FRAGMENT_SCHEMA,
        "host": host,
        "merge_target": "shared-context-bootstrap"
        if host == "antigravity"
        else "hooks",
        "owned_command_markers": [],
        "owned_command_token_sets": token_sets,
        "owned_command_suffix_token_sets": [],
        "owned_command_signatures": [
            [executable, action, f"--owner={OWNER}", platform]
            for executable in sorted(executable_names)
            for action in HOOK_ACTIONS
        ],
        "payload": {},
    }


def strip_owned_hooks(
    existing: dict[str, Any], fragment: dict[str, Any]
) -> dict[str, Any]:
    """Remove owned commands; drop the hook target only if stripping emptied it."""
    merged = merge_hook_fragment(existing, fragment)
    target = fragment["merge_target"]
    if target not in existing and merged.get(target) in ({}, []):
        merged.pop(target, None)
    return merged
