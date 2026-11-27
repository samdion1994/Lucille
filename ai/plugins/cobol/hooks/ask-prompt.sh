#!/bin/sh
# Claude Code UserPromptSubmit hook: when the prompt names a COBOL data item,
# dataset or program the checkout declares, run the zlens command that
# answers it (`zlens ask --hook`) and hand the output to the agent as
# context before its first turn. A prompt that names nothing costs one scan
# and adds nothing; a failure never blocks the prompt.
#
# Runs zlens through uvx from the zlens source that ships with this plugin
# (packages/zlens beside these hooks), so the code that runs is the installed
# plugin's version, never whatever is on main or an older `zlens` on PATH
# (#85). Without uvx (or that source) it falls back to `zlens` from PATH.
# COBOL_ASK_HOOK=off turns the hook off.
set -u

[ "${COBOL_ASK_HOOK:-on}" = "off" ] && exit 0

# The plugin root is the repository (marketplace source "./"); from this
# script that is four folders up when CLAUDE_PLUGIN_ROOT is not set.
root="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/../../../.." && pwd)}"
source="$root/packages/zlens"
if command -v uvx >/dev/null 2>&1 && [ -f "$source/pyproject.toml" ]; then
  set -- uvx --quiet --from "$source" zlens
elif command -v zlens >/dev/null 2>&1; then
  set -- zlens
else
  exit 0
fi

# uvx can fail where zlens on PATH works (offline before its first build, a
# proxy): try that one then.
if ! "$@" ask --hook 2>/dev/null && [ "$1" = uvx ] && command -v zlens >/dev/null 2>&1; then
  zlens ask --hook 2>/dev/null || true
fi
exit 0
