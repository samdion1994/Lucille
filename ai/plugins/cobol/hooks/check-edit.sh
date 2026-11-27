#!/bin/sh
# Claude Code PostToolUse hook: after an edit to a COBOL program, copybook or
# JCL member, run `zlens cobol check edits --hook` and hand its findings back
# to the agent (exit 2, findings on stderr). Any other file costs one grep.
#
# Runs zlens through uvx from the zlens source that ships with this plugin
# (packages/zlens beside these hooks), so the code that runs is the installed
# plugin's version, never whatever is on main or an older `zlens` on PATH
# (#85). Without uvx (or that source) it falls back to `zlens` from PATH.
# COBOL_CHECK_HOOK=off turns the hook off.
set -u

[ "${COBOL_CHECK_HOOK:-on}" = "off" ] && exit 0

event=$(cat)

# Only source files the check knows: programs, copybooks, JCL, procedures.
printf '%s' "$event" | grep -Eiq \
  '"file_path"[[:space:]]*:[[:space:]]*"[^"]*\.(cbl|cob|cobol|cpy|copy|cpyb|cbk|inc|jcl|job|jcljob|proc|prc)"' \
  || exit 0

# The plugin root is the repository (marketplace source "./"); from this
# script that is four folders up when CLAUDE_PLUGIN_ROOT is not set.
root="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/../../../.." && pwd)}"
source="$root/packages/zlens"
if command -v uvx >/dev/null 2>&1 && [ -f "$source/pyproject.toml" ]; then
  set -- uvx --quiet --from "$source" zlens
elif command -v zlens >/dev/null 2>&1; then
  set -- zlens
else
  echo "zlens check hook: neither uvx (with the plugin's zlens source) nor zlens is on PATH; edit not checked" >&2
  exit 1
fi

errors=$(mktemp "${TMPDIR:-/tmp}/cobol-check.XXXXXX") || exit 1
trap 'rm -f "$errors"' EXIT
printf '%s' "$event" | "$@" cobol check edits --hook 2>"$errors"
status=$?
# uvx can fail where zlens on PATH works (offline before its first build, a
# proxy): a failure that is not the check's own findings tries that one.
if [ "$status" -ne 0 ] && [ "$1" = uvx ] && command -v zlens >/dev/null 2>&1 \
  && ! { [ "$status" -eq 2 ] && grep -q '^zlens cobol check edits:' "$errors"; }; then
  printf '%s' "$event" | zlens cobol check edits --hook 2>"$errors"
  status=$?
fi

if [ "$status" -eq 2 ] && grep -q '^zlens cobol check edits:' "$errors"; then
  cat "$errors" >&2
  exit 2
fi
if [ "$status" -ne 0 ]; then
  # Our own failure (a missing or broken zlens, a crash) must never
  # block the agent: exit 1 shows it to the user only.
  head -c 2000 "$errors" >&2
  exit 1
fi
exit 0
