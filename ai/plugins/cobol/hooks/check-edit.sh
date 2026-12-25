#!/bin/sh
# Claude Code PostToolUse hook: after an edit to a COBOL program, copybook or
# JCL member, run `lu cobol check edits --hook` and hand its findings back
# to the agent (exit 2, findings on stderr). Any other file costs one grep.
#
# Runs lucille through uvx from the lucille source that ships with this plugin
# (packages/lucille beside these hooks), so the code that runs is the installed
# plugin's version, never whatever is on main or an older `lu` on PATH
# (#85). Without uvx (or that source) it falls back to `lu` from PATH.
# COBOL_CHECK_HOOK=off turns the hook off.
set -u

[ "${COBOL_CHECK_HOOK:-on}" = "off" ] && exit 0

# `lu init` wrote the same hook into this checkout's .claude/settings.json and
# lu is on PATH: that one runs, so this one stands down (never both).
if command -v lu >/dev/null 2>&1 && grep -qs 'lu cobol check edits --hook' \
  "${CLAUDE_PROJECT_DIR:-.}/.claude/settings.json"; then
  exit 0
fi

event=$(cat)

# Only source files the check knows: programs, copybooks, JCL, procedures.
printf '%s' "$event" | grep -Eiq \
  '"file_path"[[:space:]]*:[[:space:]]*"[^"]*\.(cbl|cob|cobol|cpy|copy|cpyb|cbk|inc|jcl|job|jcljob|proc|prc)"' \
  || exit 0

# The plugin root is the repository (marketplace source "./"); from this
# script that is four folders up when CLAUDE_PLUGIN_ROOT is not set.
root="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/../../../.." && pwd)}"
source="$root/packages/lucille"
if command -v uvx >/dev/null 2>&1 && [ -f "$source/pyproject.toml" ]; then
  set -- uvx --quiet --from "$source" lu
elif command -v lu >/dev/null 2>&1; then
  set -- lu
else
  echo "lucille check hook: neither uvx (with the plugin's lucille source) nor lu is on PATH; edit not checked" >&2
  exit 1
fi

errors=$(mktemp "${TMPDIR:-/tmp}/cobol-check.XXXXXX") || exit 1
trap 'rm -f "$errors"' EXIT
printf '%s' "$event" | "$@" cobol check edits --hook 2>"$errors"
status=$?
# uvx can fail where lu on PATH works (offline before its first build, a
# proxy): a failure that is not the check's own findings tries that one.
if [ "$status" -ne 0 ] && [ "$1" = uvx ] && command -v lu >/dev/null 2>&1 \
  && ! { [ "$status" -eq 2 ] && grep -q '^lu cobol check edits:' "$errors"; }; then
  printf '%s' "$event" | lu cobol check edits --hook 2>"$errors"
  status=$?
fi

if [ "$status" -eq 2 ] && grep -q '^lu cobol check edits:' "$errors"; then
  cat "$errors" >&2
  exit 2
fi
if [ "$status" -ne 0 ]; then
  # Our own failure (a missing or broken lucille, a crash) must never
  # block the agent: exit 1 shows it to the user only.
  head -c 2000 "$errors" >&2
  exit 1
fi
exit 0
