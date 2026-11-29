from __future__ import annotations

import hashlib
import json
from pathlib import Path

from keepygaga.memory_init import initialize_memory_tree
from keepygaga.pages import (
    DEFAULT_DESCRIPTIONS,
    FACT_LINE_RE,
    PROFILE_CHAR_LIMIT,
    check_memory,
    default_page,
    load_memory,
    parse_page,
    render_page,
)
from keepygaga.version import MEMORY_SCHEMA_VERSION
from tests.conftest import write_page

CONTRACT = Path(__file__).parents[1] / "contracts" / "core-memory-v2"


def _messages(report: dict[str, object], path: str) -> list[str]:
    pages = report["pages"]
    assert isinstance(pages, dict)
    return [issue["message"] for issue in pages.get(path, [])]


def test_contract_fixtures_match_manifest_and_parser() -> None:
    manifest = json.loads((CONTRACT / "contract.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == MEMORY_SCHEMA_VERSION
    assert manifest["fact_normalization"]["line_pattern"] == FACT_LINE_RE.pattern
    assert manifest["frontmatter"]["fields"] == ["description", "aliases"]
    for relative, digest in manifest["fixtures"].items():
        data = (CONTRACT / relative).read_bytes()
        assert hashlib.sha1(data).hexdigest() == digest, relative

    for name in ("profile.md", "preferences.md"):
        canonical_text = (CONTRACT / "canonical" / name).read_text(encoding="utf-8")
        canonical = parse_page(canonical_text, name)
        legacy = parse_page(
            (CONTRACT / "legacy-sources" / name).read_text(encoding="utf-8"), name
        )
        assert canonical.issues == ()
        assert render_page(canonical) == canonical_text
        if name == "profile.md":
            assert canonical.description == DEFAULT_DESCRIPTIONS[name]
        assert [fact.content for fact in legacy.facts] == [
            fact.content for fact in canonical.facts
        ]
        assert legacy.facts[0].date is None
        assert [issue.severity for issue in legacy.issues] == ["legacy"]
        assert "name, sources" in legacy.issues[0].message
    assert DEFAULT_DESCRIPTIONS["preferences.md"] in default_page("preferences.md")


def test_parse_keeps_valid_facts_and_reports_each_bad_line() -> None:
    page = parse_page(
        '---\ndescription: "d"\naliases: []\nextra: 1\n---\n'
        "- [stated] good [2026-01-02]\n"
        "free prose\n"
        "- [observed] bad date [2026-02-30]\n"
        "- [stated] good [2026-01-02]\n"
        "- [observed] undated legacy\n",
        "topics/x.md",
    )

    assert [fact.line() for fact in page.facts] == [
        "- [stated] good [2026-01-02]",
        "- [observed] undated legacy",
    ]
    messages = [issue.message for issue in page.issues]
    assert any("only description and aliases: extra" in item for item in messages)
    assert sum("body lines must be" in item for item in messages) == 1
    assert any("invalid Fact date" in item for item in messages)
    assert "duplicate Fact" in messages


def test_parse_rejects_every_splitlines_separator() -> None:
    for separator in ("\u2028", "\u2029", "\x0b", "\x0c", "\x85"):
        escaped = f"\\u{ord(separator):04x}"
        page = parse_page(
            f'---\ndescription: "a{escaped}b"\naliases: ["x{escaped}y"]\n---\n'
            f"- [stated] one{separator}two\n",
            "topics/x.md",
        )

        assert page.description is None and page.aliases == () and page.facts == ()
        assert len(page.issues) == 3, separator


def test_parse_without_frontmatter_still_reads_facts() -> None:
    page = parse_page("- [stated] kept\n", "topics/x.md")

    assert page.description is None
    assert [fact.content for fact in page.facts] == ["kept"]
    assert page.issues[0].severity == "error"


def test_check_reports_admission_and_placement_without_changing_files(
    memory_root: Path,
) -> None:
    write_page(memory_root, "preferences.md", "- [observed] guessed preference")
    write_page(
        memory_root, "profile.md", f"- [stated] {'x' * (PROFILE_CHAR_LIMIT + 1)}"
    )
    write_page(memory_root, "topics/nested/deep.md", "- [stated] misplaced")
    write_page(memory_root, "topics/Upper.md", "- [stated] bad name")
    write_page(memory_root, "people/ann.md", "- [stated] retired scope")
    (memory_root / ".obsidian").mkdir()
    (memory_root / ".obsidian" / "notes.md").write_text("ignored", encoding="utf-8")
    before = {
        path: path.read_bytes() for path in memory_root.rglob("*") if path.is_file()
    }

    report = check_memory(memory_root)

    assert report["status"] == "error"
    assert _messages(report, "preferences.md") == [
        "preferences.md accepts only stated Facts"
    ]
    assert "keep it within about 300" in _messages(report, "profile.md")[0]
    assert _messages(report, "topics/nested/deep.md")
    assert _messages(report, "topics/Upper.md")
    assert _messages(report, "people/ann.md")
    assert "people/ann.md" not in load_memory(memory_root).pages
    assert ".obsidian/notes.md" not in report["pages"]  # type: ignore[operator]
    after = {
        path: path.read_bytes() for path in memory_root.rglob("*") if path.is_file()
    }
    assert after == before


def test_check_is_clean_for_initialized_tree_and_legacy_only_warns(
    memory_root: Path,
) -> None:
    assert check_memory(memory_root)["status"] == "ok"
    (memory_root / "areas" / "home.md").write_text(
        '---\nname: "home"\ndescription: "d"\naliases: []\n---\n\n- [stated] fact\n',
        encoding="utf-8",
    )

    report = check_memory(memory_root)

    assert report["status"] == "warning"
    assert _messages(report, "areas/home.md") == [
        "legacy frontmatter fields should be removed: name"
    ]


def test_load_memory_isolates_unreadable_page(memory_root: Path) -> None:
    (memory_root / "topics" / "bad.md").write_bytes(b"\xff\xfe")
    write_page(memory_root, "topics/good.md", "- [stated] fine", description="good")

    snapshot = load_memory(memory_root)

    assert snapshot.pages["topics/good.md"].description == "good"
    assert snapshot.pages["topics/bad.md"].issues[0].severity == "error"


def test_initialize_memory_tree_is_idempotent_and_keeps_existing_pages(
    memory_root: Path,
) -> None:
    write_page(memory_root, "profile.md", "- [stated] mine")

    assert initialize_memory_tree(memory_root)["status"] == "no_op"
    assert "mine" in (memory_root / "profile.md").read_text(encoding="utf-8")
