"""Project-level subcommand: config (the resolved lucille.toml). The MCP server
is `lucille mcp` (:mod:`lucille.mcp.api`)."""

from __future__ import annotations

import argparse
from typing import Any

from ...config import ProjectConfig
from .._common import _add_compact_arg, _add_output_arg, _json_out, _text_out
from .._help import Subparsers

# -- config subcommand --------------------------------------------------------


def _build_config_parser(subparsers: Subparsers) -> None:
    p = subparsers.add_parser(
        "config",
        help="Show the effective lucille.toml project config and where it came from",
        description=(
            "Report which lucille.toml/lucille.toml is in effect for the current "
            "directory and every setting it supplies. Settings the file does "
            "not mention are omitted rather than shown at their built-in "
            "default, so what is printed is exactly what the file changes."
        ),
        epilog=(
            "Examples:\n"
            "  lucille config\n"
            "  lucille config --json\n"
            "  lucille cobol --config ./other/lucille.toml config"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_compact_arg(p)
    _add_output_arg(p)
    p.set_defaults(func=_cmd_config)


def _config_to_dict(config: ProjectConfig) -> dict[str, Any]:
    """The loaded config as JSON, with unset keys left out entirely."""

    def prune(mapping: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in mapping.items() if v not in (None, (), [], {})}

    return {
        "config_file": str(config.source) if config.source else None,
        "version": config.version,
        "project": prune(
            {
                "copybook_path": list(config.copybook_path),
                "callee_path": list(config.callee_path),
                "proc_path": list(config.proc_path),
                "source_format": config.source_format,
                "debug_lines": config.debug_lines,
                "dialect": config.dialect,
                "error_recovery": config.error_recovery,
                "seed": config.seed,
                "extensions": list(config.extensions),
                "define": list(config.define),
            }
        ),
        "data": prune(
            {
                "charset": config.data.charset,
                "endian": config.data.endian,
                "record_format": config.data.record_format,
                "record_separator": config.data.record_separator,
                "rows": config.data.rows,
            }
        ),
        "lint": prune(
            {
                "rules": list(config.lint.rules),
                "min_severity": config.lint.min_severity,
                "fail_on": config.lint.fail_on,
                "disable": list(config.lint.disable),
                "severity": dict(config.lint.severity),
                "exclude": list(config.lint.exclude),
                "baseline": config.lint.baseline,
                "scope": list(config.lint.scope),
            }
        ),
        "limits": prune(
            {
                "timeout_seconds": config.limits.timeout_seconds,
                "max_file_bytes": config.limits.max_file_bytes,
            }
        ),
        "tools": dict(config.tools),
        # Present only when some path entry is not a directory (#550).
        **(
            {"missing_directories": [path for _, path in missing]}
            if (missing := config.missing_directories())
            else {}
        ),
    }


def _cmd_config(args: argparse.Namespace) -> None:
    config: ProjectConfig = getattr(args, "_project_config", None) or ProjectConfig()
    payload = _config_to_dict(config)

    if getattr(args, "output_format", "text") == "json":
        missing = payload.get("missing_directories") or []
        payload["caveats"] = (
            [
                f"{config.source} names {len(missing)} path(s) that are not "
                "directories (see missing_directories)"
            ]
            if missing
            else []
        )
        _json_out(payload, args.compact, args.output)
        return

    lines: list[str] = []
    if config.source is None:
        lines.append(
            "No lucille.toml found (searched upward from the current directory)."
        )
        lines.append("")
        lines.append("Create one to set copybook paths, source format, dialect and")
        lines.append("record encoding once for every tool that reads it.")
        _text_out("\n".join(lines), args.output)
        return

    lines.append(f"Config file: {config.source}")
    lines.append(f"Schema version: {config.version}")
    missing = set(payload.get("missing_directories", ()))
    for section in ("project", "data", "lint", "limits"):
        values = payload[section]
        if not values:
            continue
        lines.append("")
        lines.append(f"[cobol.{section}]")
        for key, value in values.items():
            if isinstance(value, list):
                lines.append(f"  {key}:")
                lines.extend(
                    f"    - {entry}"
                    + (
                        "  (not an existing directory)"
                        if key in ("copybook_path", "callee_path", "proc_path")
                        and entry in missing
                        else ""
                    )
                    for entry in value
                )
            elif isinstance(value, bool):
                # Spelled the way the file spells it, not Python's True.
                lines.append(f"  {key}: {'true' if value else 'false'}")
            elif isinstance(value, dict):
                lines.append(f"  {key}:")
                lines.extend(f"    {k}: {v}" for k, v in value.items())
            else:
                lines.append(f"  {key}: {value}")
    for name, section_data in payload["tools"].items():
        lines.append("")
        lines.append(f"[cobol.{name}]  (read by that tool, not by lucille)")
        for key, value in section_data.items():
            lines.append(f"  {key}: {value}")
    _text_out("\n".join(lines), args.output)
