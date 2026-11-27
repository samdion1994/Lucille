#!/usr/bin/env bash
# Builds a single-file, source-free `zlens` executable with Nuitka.
#
# Compiles every zlens language and zlens mock straight to machine code in
# one pass (Nuitka follows the import graph), so the end user gets one
# binary and never runs pip/uv against the private repository. It takes the
# same arguments as the `zlens` console script (`zlens mock run ...`,
# `zlens cobol analyze ...`).
#
# Every non-.py file the package resolves via Path(__file__) needs its own
# --include-data-* flag: Nuitka does not read the wheel's file list, so a
# file can ship correctly in the wheel and still be missing from the binary.
# packaging/data_files.py lists every such file under src/zlens (the CICS
# copybook stand-ins, zlens mock's Dockerfile and dashboard assets, ...);
# the skills and plugin hooks (ai/ in the repository) are added below.
#
# Usage: scripts/build_executable.sh <output-filename>
# Run from packages/zlens, with zlens and Nuitka installed into the active
# Python environment (patchelf too on Linux). Install Nuitka through the
# `build` dependency group, which pins it (and, before Python 3.14, the
# zstandard that compresses the onefile payload) in uv.lock, not a bare
# `pip install nuitka`: at the repository root,
#   uv sync --all-packages --locked --group build
#
# The VS Code extensions' release workflows call this script (cross-repo):
# do not delete it as apparent dead code.
set -euo pipefail

OUTPUT_NAME="${1:?usage: build_executable.sh <output-filename>}"

# Without --onefile-tempdir-spec, Nuitka's onefile bootstrap re-unpacks the
# whole payload into a fresh temp dir on EVERY launch and deletes it on exit
# -- a multi-second tax paid by each of the several invocations a VS Code
# extension fires per editor switch. A stable, version-scoped directory
# under the platform cache dir lets the bootstrap's payload-hash check skip
# re-extraction for the same build and still re-extract for a different
# one. {VERSION} comes from --product-version below, read from the installed
# distribution's metadata (release-please bumps it).
ZLENS_VERSION="$(python -c 'from importlib.metadata import version; print(version("zlens"))')"
# Captured first: `set -e` does not see a failure inside `< <(...)`, and an
# empty flag list would build a binary missing files or modules.
DATA_OUT="$(python packaging/data_files.py)"
mapfile -t DATA_FLAGS <<<"$DATA_OUT"
# The modules lazy exports import by name (zlens.core.lazy), which Nuitka
# does not follow.
LAZY_OUT="$(python packaging/lazy_modules.py)"
mapfile -t LAZY_FLAGS <<<"$LAZY_OUT"
# The fingerprint the on-disk caches key on (zlens.core.build_fingerprint):
# a binary has no source files to hash at run time.
trap 'rm -f src/zlens/_build_info.py src/zlens/_build_info.py.tmp' EXIT
python -m zlens.core.build_fingerprint > src/zlens/_build_info.py.tmp
mv src/zlens/_build_info.py.tmp src/zlens/_build_info.py

python -m nuitka \
  --onefile \
  --onefile-tempdir-spec="{CACHE_DIR}/zlens/{VERSION}" \
  --product-version="$ZLENS_VERSION" \
  --output-dir=build \
  --output-filename="$OUTPUT_NAME" \
  --assume-yes-for-downloads \
  --lto=no \
  "${DATA_FLAGS[@]}" \
  "${LAZY_FLAGS[@]}" \
  --include-module=zlens._build_info \
  --include-data-dir=../../ai/skills=zlens/_data/skills \
  --include-data-dir=../../ai/plugins/cobol-testing/hooks=zlens/_data/plugin_hooks \
  packaging/nuitka_entry.py
