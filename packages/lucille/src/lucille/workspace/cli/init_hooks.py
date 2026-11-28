"""The Claude Code hooks ``lu init`` writes into ``.claude/settings.json``.

With ``lu`` only on ``PATH`` an agent seldom calls it; with these hooks lucille
runs for the agent (parser-eval, 2026-11-27: lineage at a ninth of the cost).
They are the four hooks the ``cobol`` and ``cobol-testing`` plugins bring, as
project hooks, so a checkout gets them from ``lu init`` alone:

* before a prompt, ``lu ask --hook`` and ``lu mock app diff --hook``;
* after an edit, ``lu cobol check edits --hook`` and ``lu mock affected --hook``.

Each command does nothing where ``lu`` is not on ``PATH`` (a teammate without
lucille) or its switch is ``off``. The plugins' own hooks stand down in a
checkout that holds these (``ai/plugins/*/hooks``), so nothing runs twice.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

#: The project settings file Claude Code reads, relative to the checkout.
SETTINGS_FILE = ".claude/settings.json"


@dataclass(frozen=True)
class Hook:
    """One hook: the event it runs on and the lucille command it runs."""

    event: str
    matcher: str | None
    run: str
    switch: str
    timeout: int

    @property
    def command(self) -> str:
        """The shell line: off by its switch, silent without ``lu``."""
        return (
            f'[ "${{{self.switch}:-on}}" = off ] '
            f"|| ! command -v lu >/dev/null 2>&1 || {self.run}"
        )

    def group(self) -> dict[str, Any]:
        """The matcher group ``settings.json`` holds for this hook."""
        handler = {"type": "command", "command": self.command, "timeout": self.timeout}
        group: dict[str, Any] = {"matcher": self.matcher} if self.matcher else {}
        group["hooks"] = [handler]
        return group


HOOKS: tuple[Hook, ...] = (
    Hook("UserPromptSubmit", None, "lu ask --hook", "COBOL_ASK_HOOK", 180),
    Hook(
        "UserPromptSubmit",
        None,
        "lu mock app diff --hook",
        "LUCILLE_MOCK_APP_DIFF_HOOK",
        600,
    ),
    Hook(
        "PostToolUse",
        "Edit|Write|MultiEdit",
        "lu cobol check edits --hook",
        "COBOL_CHECK_HOOK",
        120,
    ),
    Hook(
        "PostToolUse",
        "Edit|Write|MultiEdit|Bash",
        "lu mock affected --hook",
        "LUCILLE_MOCK_AFFECTED_HOOK",
        300,
    ),
)


class SettingsError(ValueError):
    """The existing settings file is not one the hooks can be added to."""


def _wired(groups: list[Any], run: str) -> bool:
    """Whether some handler in *groups* already runs *run*."""
    for group in groups:
        handlers = group.get("hooks") if isinstance(group, dict) else None
        for handler in handlers if isinstance(handlers, list) else []:
            if isinstance(handler, dict) and run in str(handler.get("command", "")):
                return True
    return False


def merge_settings(existing: str) -> str:
    """*existing* (the text of ``.claude/settings.json``, or ``""``) with every
    hook of ``HOOKS`` it does not run yet added; unchanged, byte for byte,
    when it runs them all. Everything else in the file is kept."""
    try:
        data = json.loads(existing) if existing.strip() else {}
    except ValueError as exc:
        raise SettingsError(f"not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise SettingsError("not a JSON object")
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise SettingsError('"hooks" is not an object')
    added = False
    for hook in HOOKS:
        groups = hooks.setdefault(hook.event, [])
        if not isinstance(groups, list):
            raise SettingsError(f'"hooks.{hook.event}" is not a list')
        if not _wired(groups, hook.run):
            groups.append(hook.group())
            added = True
    return json.dumps(data, indent=2) + "\n" if added else existing
