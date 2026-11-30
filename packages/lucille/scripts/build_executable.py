#!/usr/bin/env python3
"""Build a standalone one-file `lu` binary with Nuitka.

Expects the environment to have the non-editable `lucille` wheel installed
(so `hatch_build.py`'s `_build_info.py`, `_data/skills`, and `_data/plugin_hooks`
are present) together with the `build` dependency group (`nuitka`, `zstandard`).

Example (from repository root):
    uv build --package lucille --wheel --out-dir dist-wheel
    uv sync --all-packages --locked --no-dev --group build
    uv pip install --no-deps --force-reinstall dist-wheel/lucille-*.whl
    .venv/bin/python packages/lucille/scripts/build_executable.py --out dist
"""

from __future__ import annotations

import argparse
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

#: Entrypoint wrapper compiled by Nuitka so the binary runs `lucille.cli:run`.
_ENTRYPOINT_SOURCE = """\
from __future__ import annotations

from lucille.cli import run

if __name__ == "__main__":
    run()
"""

#: Packages skipped when compiling the zero-dependency core binary.
_EXCLUDED_MODULES = (
    "mcp",
    "psutil",
    "pytest",
    "unittest",
    "tkinter",
)

#: Smoke-test invocations every built binary must exit 0 on.
_SMOKE_COMMANDS: tuple[tuple[str, ...], ...] = (
    ("--version",),
    ("--help",),
    ("cobol", "--help"),
    ("jcl", "--help"),
    ("pl1", "--help"),
    ("asm", "--help"),
    ("mock", "--help"),
    ("floorplan", "--help"),
)


def default_binary_name() -> str:
    """Platform-qualified release asset name (e.g. `lu-linux-x64`, `lu-windows-x64.exe`)."""
    system = sys.platform
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    if system == "win32":
        return f"lu-windows-{arch}.exe"
    if system == "darwin":
        return f"lu-macos-{arch}"
    return f"lu-linux-{arch}"


def _lucille_version() -> str:
    import lucille

    return str(lucille.__version__)


def _nuitka_command(
    entrypoint: Path,
    output_dir: Path,
    output_name: str,
    version: str,
) -> list[str]:
    cmd = [
        sys.executable,
        "-m",
        "nuitka",
        "--onefile",
        "--assume-yes-for-downloads",
        f"--output-dir={output_dir}",
        f"--output-filename={output_name}",
        "--include-package=lucille",
        "--include-package-data=lucille",
        "--noinclude-data-files=lucille/workspace/floorplan/*.whl",
        "--company-name=Samuel Dion",
        "--product-name=Lucille",
        f"--product-version={version}",
        f"--file-version={version}",
    ]
    for module in _EXCLUDED_MODULES:
        cmd.append(f"--nofollow-import-to={module}")
    cmd.append(str(entrypoint))
    return cmd


def smoke_test(binary: Path, expected_version: str) -> None:
    """Run basic CLI invocations against *binary* to verify it starts cleanly."""
    for args in _SMOKE_COMMANDS:
        result = subprocess.run(
            [str(binary), *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Smoke test failed for {binary.name} {' '.join(args)} "
                f"(exit {result.returncode}):\n{result.stderr}"
            )
        if args == ("--version",) and expected_version not in result.stdout:
            raise RuntimeError(
                f"Expected version {expected_version!r} in --version output, "
                f"got: {result.stdout!r}"
            )


def build_binary(output_dir: Path, output_name: str, skip_smoke: bool = False) -> Path:
    """Compile the one-file `lu` binary into *output_dir* / *output_name*."""
    version = _lucille_version()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lucille-nuitka-") as work:
        entrypoint = Path(work) / "lu_entry.py"
        entrypoint.write_text(_ENTRYPOINT_SOURCE, encoding="utf-8")
        cmd = _nuitka_command(entrypoint, output_dir, output_name, version)
        subprocess.run(cmd, check=True)
    binary = output_dir / output_name
    if not binary.is_file():
        raise FileNotFoundError(f"Expected compiled binary at {binary}")
    if not skip_smoke:
        smoke_test(binary, version)
    return binary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compile a standalone one-file `lu` binary using Nuitka."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("dist"),
        help="Directory where the compiled binary is written (default: dist).",
    )
    parser.add_argument(
        "--name",
        default=default_binary_name(),
        help="Output binary filename (default: platform-qualified asset name).",
    )
    parser.add_argument(
        "--skip-smoke",
        action="store_true",
        help="Skip running smoke-test CLI commands against the built binary.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    binary = build_binary(args.out.resolve(), args.name, skip_smoke=args.skip_smoke)
    print(f"Built and verified: {binary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
