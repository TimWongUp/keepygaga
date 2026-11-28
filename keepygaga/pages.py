"""Lenient Memory Page parsing, canonical rendering, and Memory Root format checks.

Parsing never raises for bad content: each problem becomes an Issue so one malformed
page or line cannot hide the rest of memory from the rendered block.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

from yaml import YAMLError, load
from yaml.constructor import ConstructorError
from yaml.loader import SafeLoader
from yaml.nodes import MappingNode

from keepygaga.paths import DYNAMIC_DIRS, FIXED_PATHS, canonical_memory_path

FACT_LINE_RE = re.compile(
    r"^- \[(stated|observed)\] (.+?)(?: \[(\d{4}-\d{2}-\d{2})\])?$"
)
FRONTMATTER_FIELDS = ("description", "aliases")
LEGACY_FRONTMATTER_FIELDS = ("name", "sources")
PROFILE_CHAR_LIMIT = 300
DEFAULT_DESCRIPTIONS = {
    "profile.md": "用户明确陈述的稳定身份简介。",
    "preferences.md": "用户的称呼、语言、语气与回复格式偏好；所有任务默认应用",
}

Severity = Literal["error", "legacy", "warning"]


class _UniqueKeyLoader(SafeLoader):
    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict:
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ConstructorError(
                None, None, "duplicate frontmatter fields", node.start_mark
            )
        return mapping


@dataclass(frozen=True)
class Issue:
    severity: Severity
    message: str
    line: int | None = None

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "severity": self.severity,
            "message": self.message,
        }
        if self.line is not None:
            payload["line"] = self.line
        return payload


@dataclass(frozen=True)
class Fact:
    basis: Literal["stated", "observed"]
    content: str
    date: str | None = None

    def line(self) -> str:
        suffix = f" [{self.date}]" if self.date else ""
        return f"- [{self.basis}] {self.content}{suffix}"


@dataclass(frozen=True)
class Page:
    path: str
    description: str | None = None
    aliases: tuple[str, ...] = ()
    facts: tuple[Fact, ...] = ()
    issues: tuple[Issue, ...] = field(default_factory=tuple)


def normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


# Every character str.splitlines() breaks on, plus NUL.
LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029\x00")


def _breaks_line(text: str) -> bool:
    return not LINE_BREAKS.isdisjoint(text)


def _one_line(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = normalize_text(value).strip()
    if not stripped or _breaks_line(stripped):
        return None
    return stripped


def _split_frontmatter(lines: list[str]) -> tuple[list[str] | None, int]:
    """Return the header lines and the index of the first body line."""
    if not lines or lines[0].strip() != "---":
        return None, 0
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return lines[1:index], index + 1
    return None, 0


def _parse_metadata(
    header: list[str], issues: list[Issue]
) -> tuple[str | None, tuple[str, ...]]:
    try:
        metadata: Any = load("\n".join(header), Loader=_UniqueKeyLoader)
    except YAMLError as exc:
        issues.append(Issue("error", f"frontmatter could not be parsed: {exc}"))
        return None, ()
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        issues.append(Issue("error", "frontmatter must be a mapping"))
        return None, ()
    legacy = [key for key in LEGACY_FRONTMATTER_FIELDS if key in metadata]
    if legacy:
        issues.append(
            Issue(
                "legacy",
                "legacy frontmatter fields should be removed: " + ", ".join(legacy),
            )
        )
    unknown = sorted(
        str(key)
        for key in metadata
        if key not in FRONTMATTER_FIELDS and key not in LEGACY_FRONTMATTER_FIELDS
    )
    if unknown:
        issues.append(
            Issue(
                "error",
                "frontmatter allows only description and aliases: "
                + ", ".join(unknown),
            )
        )
    description = _one_line(metadata.get("description"))
    if description is None:
        issues.append(Issue("error", "description must be one non-empty line"))
    return description, _parse_aliases(metadata.get("aliases", []), issues)


def _parse_aliases(raw_aliases: object, issues: list[Issue]) -> tuple[str, ...]:
    aliases: list[str] = []
    if not isinstance(raw_aliases, list):
        issues.append(Issue("error", "aliases must be a list of strings"))
        raw_aliases = []
    for alias in raw_aliases:
        normalized = _one_line(alias)
        if normalized is None:
            issues.append(Issue("error", "each alias must be one non-empty line"))
        elif normalized not in aliases:
            aliases.append(normalized)
    return tuple(aliases)


def _parse_fact(line: str, number: int, issues: list[Issue]) -> Fact | None:
    match = None if _breaks_line(line) else FACT_LINE_RE.fullmatch(line)
    if match is None:
        issues.append(
            Issue(
                "error",
                "body lines must be `- [stated|observed] content [YYYY-MM-DD]`",
                number,
            )
        )
        return None
    basis, content, raw_date = match.groups()
    if raw_date is not None:
        try:
            date.fromisoformat(raw_date)
        except ValueError:
            issues.append(Issue("error", f"invalid Fact date {raw_date}", number))
            return None
    return Fact(basis=basis, content=content.strip(), date=raw_date)  # type: ignore[arg-type]


def parse_page(text: str, path: str) -> Page:
    lines = normalize_text(text).split("\n")
    issues: list[Issue] = []
    header, body_start = _split_frontmatter(lines)
    if header is None:
        issues.append(Issue("error", "page must begin with --- frontmatter ---"))
        description, aliases = None, ()
    else:
        description, aliases = _parse_metadata(header, issues)
    facts: list[Fact] = []
    seen: set[tuple[str, str]] = set()
    for number, line in enumerate(lines[body_start:], start=body_start + 1):
        if not line.strip():
            continue
        fact = _parse_fact(line, number, issues)
        if fact is None:
            continue
        if (fact.basis, fact.content) in seen:
            issues.append(Issue("error", "duplicate Fact", number))
            continue
        seen.add((fact.basis, fact.content))
        facts.append(fact)
    _admission_issues(path, facts, issues)
    return Page(path, description, aliases, tuple(facts), tuple(issues))


def _admission_issues(path: str, facts: list[Fact], issues: list[Issue]) -> None:
    if path == "preferences.md" and any(fact.basis != "stated" for fact in facts):
        issues.append(Issue("error", "preferences.md accepts only stated Facts"))
    if path == "profile.md":
        length = sum(len(fact.content) for fact in facts)
        if length > PROFILE_CHAR_LIMIT:
            issues.append(
                Issue(
                    "warning",
                    f"Profile is {length} characters; keep it within about {PROFILE_CHAR_LIMIT}",
                )
            )


def render_page(page: Page) -> str:
    lines = [
        "---",
        f"description: {json.dumps(page.description or '', ensure_ascii=False)}",
        "aliases: "
        + json.dumps(list(page.aliases), ensure_ascii=False, separators=(",", ":")),
        "---",
    ]
    if page.facts:
        lines.append("")
        lines.extend(fact.line() for fact in page.facts)
    return "\n".join(lines) + "\n"


def default_page(path: str) -> str:
    return render_page(Page(path, DEFAULT_DESCRIPTIONS[path]))


@dataclass(frozen=True)
class MemorySnapshot:
    root: Path
    pages: dict[str, Page]
    misplaced: tuple[str, ...]

    @property
    def dynamic_paths(self) -> list[str]:
        return sorted(path for path in self.pages if path not in FIXED_PATHS)


def _read(path: Path, relative: str) -> Page:
    try:
        if path.is_symlink() or not path.is_file():
            return Page(
                relative, issues=(Issue("error", "page is not a regular file"),)
            )
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return Page(
            relative, issues=(Issue("error", f"page could not be read: {exc}"),)
        )
    return parse_page(text, relative)


def _misplaced_markdown(root: Path, accepted: set[str]) -> list[str]:
    found: list[str] = []
    for candidate in root.rglob("*.md"):
        relative = candidate.relative_to(root)
        if any(part.startswith(".") for part in relative.parts):
            continue
        key = relative.as_posix()
        if key not in accepted:
            found.append(key)
    return sorted(found)


def load_memory(root: Path) -> MemorySnapshot:
    """Read every allowed page under Memory Root; missing fixed pages are issues."""
    pages: dict[str, Page] = {}
    for relative in FIXED_PATHS:
        target = root / relative
        pages[relative] = (
            _read(target, relative)
            if target.exists() or target.is_symlink()
            else Page(relative, issues=(Issue("error", "fixed page is missing"),))
        )
    for scope in DYNAMIC_DIRS:
        directory = root / scope
        if not directory.is_dir() or directory.is_symlink():
            continue
        for candidate in sorted(directory.glob("*.md")):
            relative = f"{scope}/{candidate.name}"
            try:
                canonical_memory_path(relative)
            except ValueError:
                continue
            pages[relative] = _read(candidate, relative)
    return MemorySnapshot(root, pages, tuple(_misplaced_markdown(root, set(pages))))


def check_memory(root: Path) -> dict[str, object]:
    """Report format problems without changing anything."""
    if not root.is_dir():
        return {
            "status": "error",
            "root": str(root),
            "message": "Memory Root does not exist",
            "pages": {},
        }
    snapshot = load_memory(root)
    pages = {
        path: [issue.as_dict() for issue in page.issues]
        for path, page in snapshot.pages.items()
        if page.issues
    }
    for path in snapshot.misplaced:
        pages[path] = [
            Issue(
                "error",
                "pages belong only directly under topics/, areas/, or people/ "
                "with a lowercase kebab-case name",
            ).as_dict()
        ]
    severities = {issue["severity"] for issues in pages.values() for issue in issues}
    status = "error" if "error" in severities else "warning" if severities else "ok"
    return {
        "status": status,
        "root": str(root),
        "pages_checked": len(snapshot.pages),
        "pages": pages,
    }
