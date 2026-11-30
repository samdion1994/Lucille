# Third-Party Notices

Lucille's core Python package (`packages/lucille/src/lucille`) has zero third-party runtime dependencies and is licensed under the GNU AGPL v3.0 or later ([LICENSE](LICENSE)).

This file documents third-party test corpora, optional runtime dependencies, and optional external toolchains referenced or distributed alongside the repository.

## Bundled Third-Party Components & Test Corpora

### Floorplan Viewer
- **Location:** `packages/lucille/src/lucille/workspace/floorplan/`
- **Upstream:** [`haydenschmitty/floorplan`](https://github.com/haydenschmitty/floorplan)
- **License:** MIT License — interactive architecture map viewer used by `lu floorplan`.

### NIST COBOL-85 Validation Suite (CCVS85)
- **Location:** `packages/lucille/examples/cobol/cobol/` and `packages/lucille/examples/mock/nist-cobol85/`
- **Provenance:** National Institute of Standards and Technology (NIST) COBOL-85 Compiler Validation System.
- **License:** Public domain (work of the United States Government, 17 U.S.C. § 105). Individual `.CBL` files retain their original historical header strings (e.g., `COPYRIGHT 1985` test-harness output literals) verbatim for fidelity.

## Optional Downloaded Toolchain (`lu mock setup`)

`lu mock` can optionally download a relocatable GnuCOBOL 3.2 toolchain from Lucille's `gnucobol-*` GitHub releases so COBOL unit tests run natively without Docker. Those archives are **not** bundled in this git repository or the `lucille` Python package.

- **Corresponding source:** Each `gnucobol-*` GitHub release attaches the upstream `gnucobol-3.2.tar.xz` source tarball and `SHA256SUMS`.
- **Component licenses (Windows MinGW build):** Full license texts and upstream source links for GnuCOBOL (GPL-3.0-or-later / LGPL-3.0-or-later), GMP, Berkeley DB (AGPL-3.0), cJSON (MIT), PDCursesMod (Public Domain), GCC/MinGW runtime, Binutils, gettext, libiconv, expat, zlib, and bzip2 are listed in [`packages/lucille/scripts/mock/gnucobol/licenses-windows/README.txt`](packages/lucille/scripts/mock/gnucobol/licenses-windows/README.txt).
- **Linux build script:** [`packages/lucille/scripts/mock/gnucobol/build-linux.sh`](packages/lucille/scripts/mock/gnucobol/build-linux.sh).

## Optional Python Extras

Installed only when explicitly requested (`lucille[mcp]` or `lucille[profiling]`):

- **`mcp`** (`>=1.10,<2`): MIT License — Model Context Protocol Python SDK.
- **`psutil`** (`>=5.9`): BSD 3-Clause License — process timing and memory profiling for `--profile`.

## External Benchmarks and Examples (Not Bundled)

- **AWS CardDemo** (`aws-samples/aws-mainframe-modernization-carddemo`, Apache-2.0): Referenced in documentation and `packages/lucille/examples/mock/carddemo-whole-app/README.md`, but **not** included in this repository. Users clone it separately when running those walkthroughs.
