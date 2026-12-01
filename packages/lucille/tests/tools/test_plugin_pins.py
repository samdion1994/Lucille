"""The Claude Code and GitHub Copilot plugins never install lucille from an unpinned git URL
(#85): what runs on a user's machine must be the plugin's own version."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]

#: A lucille git URL (any scheme) and the ref after ``@``, if any.
_GIT_URL = re.compile(
    r"git\+(?:https|ssh|http|file)://(?:[^\s\"'#@/]+@)?"
    r"[^\s\"'#@]*lucille(?:\.git)?(?:@([^\s\"'#]+))?",
    re.IGNORECASE,
)
#: A ref that names one commit: a release tag or a commit SHA.
_PINNED_REF = re.compile(r"^(?:v\d+\.\d+\.\d+|[0-9a-f]{7,40})$")


class _Unpinned:
    """``findall`` of the lucille git URLs whose ref is missing or moves."""

    @staticmethod
    def findall(text: str) -> list[str]:
        return [
            m.group(0)
            for m in _GIT_URL.finditer(text)
            if not (m.group(1) and _PINNED_REF.match(m.group(1)))
        ]

    @classmethod
    def search(cls, text: str) -> bool:
        return bool(cls.findall(text))


_UNPINNED = _Unpinned()


def _plugin_files() -> list[Path]:
    files = [REPO / ".claude-plugin" / "marketplace.json"]
    files += sorted((REPO / ".github" / "plugin").glob("*.json"))
    files += sorted(p for p in (REPO / "ai" / "plugins").rglob("*") if p.is_file())
    return files


def test_the_pattern_tells_pinned_from_unpinned() -> None:
    url = "git+https://github.com/samdion1994/Lucille"
    assert _UNPINNED.search(f"{url}#subdirectory=packages/lucille")
    assert _UNPINNED.search(f"'lucille @ {url}'")
    assert not _UNPINNED.search(f"{url}@v1.0.0#subdirectory=packages/lucille")
    assert not _UNPINNED.search(f"{url}.git@0123abc")
    # A branch moves: not a pin.
    assert _UNPINNED.search(f"{url}@main#subdirectory=packages/lucille")
    assert _UNPINNED.search("git+ssh://git@github.com/samdion1994/Lucille")


@pytest.mark.parametrize(
    "path", _plugin_files(), ids=lambda p: str(p.relative_to(REPO))
)
def test_no_plugin_file_installs_lucille_from_an_unpinned_url(path: Path) -> None:
    text = path.read_text(encoding="utf-8", errors="replace")
    found = _UNPINNED.findall(text)
    assert not found, f"{path.relative_to(REPO)} installs lucille unpinned: {found}"
