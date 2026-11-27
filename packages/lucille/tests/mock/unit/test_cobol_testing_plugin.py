"""The cobol-testing plugin: the four packaged skills, the marketplace
entry that exposes them, and the CLI reference the
`lucille mock` skill hand-maintains (pinned against argparse here so a new
flag cannot ship undocumented to the assistant)."""

import argparse
import json
from pathlib import Path

from lucille.mock.cli.main import build_parser
from lucille.mock.project.skills import SKILL_NAMES, SKILLS_ROOT

REPO = Path(__file__).resolve().parents[3]


def _frontmatter(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    return text[4 : text.index("\n---\n", 4)]


def test_every_packaged_skill_has_matching_frontmatter():
    on_disk = sorted(p.name for p in SKILLS_ROOT.iterdir() if p.is_dir())
    assert on_disk == sorted(SKILL_NAMES)
    for name in SKILL_NAMES:
        frontmatter = _frontmatter(SKILLS_ROOT / name / "SKILL.md")
        assert f"name: {name}\n" in frontmatter + "\n"
        assert "description:" in frontmatter


COBOL_TEST_REFERENCES = ("intent-assertions.md", "verification-levels.md", "report.md")


def test_cobol_test_points_at_every_reference_file():
    text = (SKILLS_ROOT / "cobol-test" / "SKILL.md").read_text(encoding="utf-8")
    for name in COBOL_TEST_REFERENCES:
        assert f"reference/{name}" in text
        assert (SKILLS_ROOT / "cobol-test" / "reference" / name).stat().st_size > 0


def test_cobol_test_teaches_the_contract():
    text = (SKILLS_ROOT / "cobol-test" / "SKILL.md").read_text(encoding="utf-8")
    for phrase in (
        "*> INTENT:",
        "*> CHARACTERIZATION:",
        "Never edit the program under test",
        "lucille mock journal",
        "lucille mock report",
        "--execute",
        "--mutate",
    ):
        assert phrase in text


def test_skills_reference_the_real_label_and_level_vocabulary():
    from lucille.mock.analysis.assertion_labels import RECORDED_LABEL
    from lucille.mock.analysis.dialect_risk import MESSAGES

    intent = (
        SKILLS_ROOT / "cobol-test" / "reference" / "intent-assertions.md"
    ).read_text(encoding="utf-8")
    assert RECORDED_LABEL in intent
    levels = (
        SKILLS_ROOT / "cobol-test" / "reference" / "verification-levels.md"
    ).read_text(encoding="utf-8")
    for code in MESSAGES:
        assert f"`{code}`" in levels, code


def test_report_reference_lists_every_finding_category():
    text = (SKILLS_ROOT / "cobol-test" / "reference" / "report.md").read_text(
        encoding="utf-8"
    )
    source = (REPO / "src/lucille/mock" / "report" / "test_report.py").read_text(
        encoding="utf-8"
    )
    import re

    categories = set(
        re.findall(r'add\(\s*"(?:high|medium|low|info)",\s*"([a-z-]+)"', source)
    )
    categories |= set(re.findall(r'risk\["severity"\],\s*"([a-z-]+)"', source))
    assert categories
    for category in categories:
        assert f"`{category}`" in text, category


MARKET = REPO.parents[1] / ".claude-plugin" / "marketplace.json"


def _entry() -> dict:
    market = json.loads(MARKET.read_text(encoding="utf-8"))
    (entry,) = [p for p in market["plugins"] if p["name"] == "cobol-testing"]
    return entry


def test_plugin_entry_exposes_the_packaged_skills():
    entry = _entry()
    assert entry["source"] == "./"
    listed = {Path(path).name for path in entry["skills"]}
    assert listed == set(SKILL_NAMES)
    for path in entry["skills"]:
        assert (REPO.parents[1] / path).resolve().parent == SKILLS_ROOT.resolve()


def test_plugin_entry_hooks_are_the_packaged_hooks():
    from lucille.mock.project.skills import PLUGIN_HOOKS_ROOT

    hooks = json.loads((PLUGIN_HOOKS_ROOT / "hooks.json").read_text(encoding="utf-8"))
    assert _entry()["hooks"] == hooks["hooks"]


def test_plugin_version_tracks_the_package_version():
    from lucille.mock import __version__

    assert _entry()["version"] == __version__


def test_export_manifest_matches_the_marketplace_entry():
    from lucille.mock.project.skills import PLUGIN_MANIFEST

    entry = _entry()
    for key in ("description", "author", "homepage", "license", "keywords"):
        assert PLUGIN_MANIFEST[key] == entry[key], key


def _option_strings(parser: argparse.ArgumentParser, prefix: str):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                yield from _option_strings(sub, f"{prefix} {name}".strip())
        for option in action.option_strings:
            if option.startswith("--") and option != "--help":
                yield prefix, option


def test_every_cli_flag_is_in_the_skill_reference():
    text = (SKILLS_ROOT / "lucille-mock" / "reference" / "cli-flags.md").read_text(
        encoding="utf-8"
    )
    parser = build_parser()
    subparsers = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    missing = [
        name for name in subparsers.choices if f"lucille mock {name}" not in text
    ]
    missing += [
        f"{command} {option}"
        for command, option in _option_strings(parser, "")
        if option not in text and command
    ]
    assert not missing, (
        "ai/skills/lucille-mock/reference/cli-flags.md does not mention: "
        + ", ".join(missing)
    )
