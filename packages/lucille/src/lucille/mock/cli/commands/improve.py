"""`lu mock improve`: closed-loop, self-verifying AI test synthesis for `.cut` suites."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from lucille.core.ai import add_ai_flags
from lucille.core.cli_flags import add_jobs, comma_list
from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.mock.cli._args import _timeout_seconds, add_format


def _positive_int(value: str) -> int:
    """argparse ``type=`` for positive integer options (``>= 1``)."""
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid int value: {value!r}") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1 (got {parsed})")
    return parsed


def _emit_improve_error(
    args: argparse.Namespace, message: str, *, code: str = "error"
) -> None:
    """Emit an error cleanly in either JSON or text mode."""
    if getattr(args, "json", False):
        from lucille.core.output import emit

        emit({"ok": False, "error": message, "code": code})
    else:
        print(f"lu mock improve: {message}", file=sys.stderr)


def _normalize_target_args(args: argparse.Namespace) -> str | None:
    """Map positional ``suite`` onto ``args.cut`` / ``args.program`` for discovery."""
    suite_arg: str | None = getattr(args, "suite", None)
    if suite_arg is None:
        return None
    if suite_arg.lower().endswith(".cut"):
        if args.cut is not None:
            return "pass either positional SUITE or --cut, not both"
        args.cut = suite_arg
        return None
    if args.program is not None:
        return "pass either a COBOL program positionally or --program, not both"
    args.program = suite_arg
    return None


def _validate_operators(operators: list[str] | None) -> str | None:
    """Check ``--operators`` values against known mutation operators."""
    if not operators:
        return None
    from lucille.mock.mutation.improve import KNOWN_OPERATORS

    valid = set(KNOWN_OPERATORS)
    unknown = sorted({op.lower() for op in operators if op.lower() not in valid})
    if unknown:
        choices = ", ".join(KNOWN_OPERATORS)
        return f"unknown --operators value(s): {', '.join(unknown)} (valid: {choices})"
    return None


def _build_improve_options(args: argparse.Namespace) -> Any:
    """Translate parsed CLI arguments into :class:`ImproveOptions`."""
    from lucille.mock.mutation.improve import ImproveOptions

    return ImproveOptions(
        copybook_paths=tuple(args.copybook_path or ()),
        timeout_seconds=args.timeout,
        jobs=args.jobs,
        coverage_gate=args.coverage_gate,
        mainframe_signs=args.signs == "mainframe",
        toolchain=args.toolchain,
        max_mutants=args.max_mutants,
        max_cases=args.max_cases,
        max_rounds=args.max_rounds,
        batch_size=args.batch_size,
        operators=tuple(args.operators or ()),
        paragraphs=tuple(args.paragraphs or ()),
        out_path=Path(args.out) if args.out else None,
        dry_run=bool(args.dry_run),
    )


def _resolve_improve_inputs(args: argparse.Namespace) -> tuple[Path, Path] | int:
    """Validate CLI args and resolve the ``(source_path, cut_path)`` pair."""
    import io

    from lucille.mock._console import capture
    from lucille.mock.cli._common import _apply_config_to_args, _resolve_program_and_cut

    if (arg_err := _normalize_target_args(args)) is not None:
        _emit_improve_error(args, arg_err, code="usage_error")
        return USAGE
    if (op_err := _validate_operators(args.operators)) is not None:
        _emit_improve_error(args, op_err, code="usage_error")
        return USAGE
    if getattr(args, "json", False):
        buf = io.StringIO()
        with capture(buf):
            pair = _resolve_program_and_cut("lu mock improve", args)
        if pair is None:
            detail = (
                buf.getvalue().strip() or "could not resolve program and .cut suite"
            )
            _emit_improve_error(args, detail, code="not_found")
            return FINDINGS
    else:
        pair = _resolve_program_and_cut("lu mock improve", args)
        if pair is None:
            return FINDINGS
    source_path, cut_path = pair
    _apply_config_to_args(args, source_path)
    return source_path, cut_path


def _check_bounded_int(value: Any, label: str, max_value: int) -> int:
    from lucille.core.config import ConfigError

    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"{label} must be a positive integer")
    if value > max_value:
        raise ConfigError(f"{label} must be at most {max_value}")
    return int(value)


def _parse_ai_table(path: Path) -> Any:
    """Load ``[ai]`` from an explicit ``--config`` file with strict key checks."""
    from lucille.core.ai import (
        DEFAULT_MAX_TURNS,
        DEFAULT_TIMEOUT,
        ENGINE_CHOICES,
        MAX_MAX_TURNS,
        MAX_TIMEOUT,
        AIConfig,
    )
    from lucille.core.config import ConfigError, read_config

    cfg = read_config(path)
    table = cfg.table("ai")
    if not table:
        return AIConfig()
    where = f"{cfg.path}: [ai]"
    unknown = sorted(set(table) - {"engine", "model", "timeout", "max_turns"})
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(unknown)}")
    engine = str(table.get("engine", "auto")).strip()
    if engine not in ENGINE_CHOICES:
        raise ConfigError(f"{where}: engine must be one of {', '.join(ENGINE_CHOICES)}")
    model = table.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise ConfigError(f"{where}: model must be a non-empty string")
    timeout = _check_bounded_int(
        table.get("timeout", DEFAULT_TIMEOUT), f"{where}: timeout", MAX_TIMEOUT
    )
    max_turns = _check_bounded_int(
        table.get("max_turns", DEFAULT_MAX_TURNS), f"{where}: max_turns", MAX_MAX_TURNS
    )
    return AIConfig(
        engine=engine,
        model=model.strip() if isinstance(model, str) else None,
        timeout=timeout,
        max_turns=max_turns,
    )


def _env_opt(name: str) -> str | None:
    import os

    raw = os.environ.get(name)
    return raw.strip() if raw and raw.strip() else None


def _env_pos_int(name: str, *, max_value: int | None = None) -> int | None:
    from lucille.core.config import ConfigError

    raw = _env_opt(name)
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"${name} must be a positive integer") from exc
    if value <= 0:
        raise ConfigError(f"${name} must be a positive integer")
    if max_value is not None and value > max_value:
        raise ConfigError(f"${name} must be at most {max_value}")
    return value


def _merge_ai_overrides(base: Any, args: argparse.Namespace) -> Any:
    """Apply CLI > env > *base* precedence without touching disk config files."""
    import re

    from lucille.core.ai import (
        ENGINE_CHOICES,
        MAX_MAX_TURNS,
        MAX_TIMEOUT,
        AIConfig,
    )
    from lucille.core.config import ConfigError

    engine = (args.engine or "").strip() or _env_opt("LUCILLE_AI_ENGINE") or base.engine
    if engine not in ENGINE_CHOICES:
        raise ConfigError(
            f"AI engine must be one of {', '.join(ENGINE_CHOICES)} (got {engine!r})"
        )
    model = (args.model or "").strip() or _env_opt("LUCILLE_AI_MODEL") or base.model
    if model is not None and not re.fullmatch(
        r"[A-Za-z0-9_][A-Za-z0-9._:/@+\[\]-]{0,127}", model
    ):
        raise ConfigError(f"AI model: invalid model name {model!r}")
    raw_timeout = (
        args.ai_timeout
        if args.ai_timeout is not None
        else (_env_pos_int("LUCILLE_AI_TIMEOUT", max_value=MAX_TIMEOUT) or base.timeout)
    )
    timeout = _check_bounded_int(raw_timeout, "AI timeout", MAX_TIMEOUT)
    raw_max_turns = (
        _env_pos_int("LUCILLE_AI_MAX_TURNS", max_value=MAX_MAX_TURNS) or base.max_turns
    )
    max_turns = _check_bounded_int(raw_max_turns, "AI max_turns", MAX_MAX_TURNS)
    return AIConfig(
        engine=engine,
        model=model,
        claude=(args.claude or "").strip()
        or _env_opt("LUCILLE_AI_CLAUDE")
        or _env_opt("FLOORPLAN_CLAUDE"),
        copilot=(args.copilot or "").strip()
        or _env_opt("LUCILLE_AI_COPILOT")
        or _env_opt("FLOORPLAN_COPILOT"),
        timeout=timeout,
        max_turns=max_turns,
    )


def _resolve_improve_ai_config(args: argparse.Namespace, cut_path: Path) -> Any:
    """Resolve ``[ai]`` honoring ``--no-config``, ``--config``, and ``selected_config``."""
    from lucille.core.ai import AIConfig, resolve_ai_config
    from lucille.mock.project.config import config_argv

    argv = config_argv()
    disabled = bool(getattr(args, "no_config", False)) or argv == ["--no-config"]
    explicit = getattr(args, "config", None)
    if explicit is None and len(argv) == 2 and argv[0] == "--config":
        explicit = argv[1]
    if disabled:
        return _merge_ai_overrides(AIConfig(), args)
    if explicit is not None:
        return _merge_ai_overrides(_parse_ai_table(Path(explicit).resolve()), args)
    return resolve_ai_config(
        start_dir=cut_path.parent,
        engine=args.engine,
        model=args.model,
        claude=args.claude,
        copilot=args.copilot,
        timeout=args.ai_timeout,
    )


def _cmd_improve(args: argparse.Namespace) -> int:
    """Synthesize and self-verify mutation-killing ``.cut`` test cases."""
    from lucille.core.ai import AIError
    from lucille.core.config import ConfigError
    from lucille.core.output import emit
    from lucille.mock._lines import SourceEncodingError
    from lucille.mock.mutation.improve import (
        ImproveError,
        format_improve_report,
        improve_suite,
    )
    from lucille.mock.runtime.toolchain import ToolchainNotAvailableError

    resolved = _resolve_improve_inputs(args)
    if isinstance(resolved, int):
        return resolved
    source_path, cut_path = resolved

    try:
        ai_config = _resolve_improve_ai_config(args, cut_path)
        options = _build_improve_options(args)
        report = improve_suite(
            source_path,
            cut_path,
            ai_config=ai_config,
            options=options,
        )
    except ConfigError as exc:
        _emit_improve_error(args, str(exc), code="config_error")
        return USAGE
    except AIError as exc:
        _emit_improve_error(args, exc.message, code=exc.code)
        return FINDINGS
    except ImproveError as exc:
        _emit_improve_error(args, exc.message, code="improve_error")
        return exc.exit_code
    except SourceEncodingError as exc:
        _emit_improve_error(args, str(exc), code="encoding_error")
        return FINDINGS
    except ToolchainNotAvailableError as exc:
        _emit_improve_error(args, str(exc), code="toolchain_error")
        return FINDINGS
    except OSError as exc:
        _emit_improve_error(args, str(exc), code="io_error")
        return FINDINGS

    if getattr(args, "json", False):
        emit({"ok": True, **report.to_dict()})
    else:
        for note in report.notes:
            print(f"lu mock improve: {note}")
        print(format_improve_report(report))
    return OK


def register_improve(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add ``lu mock improve`` to the top-level parser."""
    improve_parser = subparsers.add_parser(
        "improve",
        help=(
            "Synthesize and self-verify new .cut test cases to kill surviving "
            "mutants using a local AI CLI with GnuCOBOL as judge"
        ),
    )
    improve_parser.add_argument(
        "suite",
        nargs="?",
        metavar="SUITE",
        help=(
            "Path to the .cut test suite to improve (or COBOL program whose "
            "sibling .cut suite will be improved)"
        ),
    )
    improve_parser.add_argument(
        "--program",
        metavar="FILE",
        default=None,
        help="COBOL program under test (inferred from SUITE when omitted)",
    )
    improve_parser.add_argument(
        "--cut",
        metavar="FILE",
        default=None,
        help="Explicit .cut suite path (when passing a COBOL program positionally)",
    )
    improve_parser.add_argument(
        "-I",
        "--copybook-path",
        dest="copybook_path",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory to search for copybooks (repeatable)",
    )
    improve_parser.add_argument(
        "--extra-copybook-path",
        action="append",
        metavar="DIR",
        help="Extra directory appended after --copybook-path / config paths",
    )
    improve_parser.add_argument(
        "--toolchain",
        choices=("auto", "docker", "native"),
        default=None,
        help="GnuCOBOL toolchain backend override (default: $LUCILLE_MOCK_TOOLCHAIN or auto)",
    )
    improve_parser.add_argument(
        "--signs",
        choices=("native", "mainframe"),
        default="native",
        help="Signed DISPLAY representation (native or mainframe; default: native)",
    )
    improve_parser.add_argument(
        "--timeout",
        type=_timeout_seconds,
        default=15,
        help="Per-run execution timeout in seconds (default: 15)",
    )
    add_jobs(improve_parser).help = "Run N baseline mutants in parallel (default: 1)"
    improve_parser.add_argument(
        "--no-coverage-gate",
        dest="coverage_gate",
        action="store_false",
        help="Build and run every mutant instead of coverage-gating uncovered lines",
    )
    improve_parser.add_argument(
        "--max-mutants",
        type=_positive_int,
        default=None,
        metavar="N",
        help="Maximum number of generated mutants to evaluate",
    )
    improve_parser.add_argument(
        "--max-cases",
        type=_positive_int,
        default=5,
        metavar="N",
        help="Maximum new verified .cut test cases to keep per run (default: 5)",
    )
    improve_parser.add_argument(
        "--max-rounds",
        type=_positive_int,
        default=1,
        metavar="N",
        help="Maximum AI synthesis rounds over remaining surviving mutants (default: 1)",
    )
    improve_parser.add_argument(
        "--batch-size",
        type=_positive_int,
        default=5,
        metavar="N",
        help="Maximum surviving mutants per AI prompt batch (default: 5)",
    )
    improve_parser.add_argument(
        "--operators",
        type=comma_list,
        action="extend",
        default=None,
        metavar="LIST",
        help=(
            "Comma-separated mutation operators to target "
            "(rel-swap, arith-verb-swap, move-literal, boundary-literal, stmt-delete)"
        ),
    )
    improve_parser.add_argument(
        "--paragraphs",
        type=comma_list,
        action="extend",
        default=None,
        metavar="LIST",
        help="Comma-separated paragraph/section names to restrict mutation analysis",
    )
    improve_parser.add_argument(
        "--out",
        metavar="FILE",
        default=None,
        help="Write the improved .cut suite to FILE instead of updating SUITE in place",
    )
    improve_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview verified generated test cases without writing any .cut file",
    )
    add_format(
        improve_parser,
        "Print one structured JSON report on stdout instead of text",
    )
    add_ai_flags(improve_parser)
    improve_parser.set_defaults(func=_cmd_improve)
