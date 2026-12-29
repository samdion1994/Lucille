"""Subcommand ``format`` — AST-based pretty-printer for COBOL source files."""

from __future__ import annotations

import argparse
import difflib
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.core import atomic_write, preprocessors
from lucille.core.exit_codes import FINDINGS, OK
from lucille.core.lines import split_source_lines
from lucille.core.source_io import (
    decode_source,
    detect_file_encoding,
    is_ebcdic_codec,
)

from ..._source_text.source_format import detect_fixed_format
from ...models.program import CobolProgram
from ...models.statements import CopyStatement
from .._common import (
    _add_copybook_args,
    _add_define_args,
    _add_dialect_arg,
    _add_encoding_arg,
    _add_error_recovery_arg,
    _add_output_arg,
    _add_source_format_args,
    _do_parse,
    _fail,
    _read_source,
)
from .._help import Subparsers

_DIRECTIVE_LINE_RE = re.compile(
    r"^(?:>>|\$(?:SET|IF|ELSE|END|REGION|END-REGION|DISPLAY)\b"
    r"|(?:CBL|PROCESS)(?:\s|$)|TITLE\s+['\"]|REPLACE\s+)",
    re.IGNORECASE,
)
_STAR_DIRECTIVE_RE = re.compile(r"^\*(?:CBL|CONTROL)(?:\s|$)", re.IGNORECASE)
_COPY_WORD_RE = re.compile(r"(?<![A-Za-z0-9_-])COPY(?![A-Za-z0-9_-])", re.IGNORECASE)
_EXEC_SQL_INCLUDE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])EXEC\s+SQL\s+INCLUDE(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _RawFileInfo:
    """Original bytes metadata needed for faithful ``--in-place`` write-back."""

    decoded_text: str
    encoding: str
    newline: str
    bom_prefix: bytes
    preprocessed_changed: bool


def _build_format_parser(subparsers: Subparsers) -> None:
    """Register the ``format`` subcommand on *subparsers*."""
    p = subparsers.add_parser(
        "format",
        help="Format a COBOL source file from its parsed AST",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  lu cobol format program.cbl\n"
            "  lu cobol format program.cbl --style free --indent 2\n"
            "  lu cobol format program.cbl --check --diff\n"
            "  lu cobol format program.cbl --in-place --allow-lossy"
        ),
    )
    p.add_argument("file", help="Path to the COBOL source file")
    _add_encoding_arg(p)
    _add_source_format_args(p)
    _add_dialect_arg(p)
    _add_error_recovery_arg(p)
    _add_copybook_args(p, strict_flag=True)
    _add_define_args(p, analysis=False)
    p.add_argument(
        "--style",
        choices=["fixed", "free"],
        default="fixed",
        help="Output source layout: fixed (cols 8/12/72) or free (default: fixed)",
    )
    p.add_argument(
        "--indent",
        type=int,
        default=4,
        metavar="N",
        help="Spaces per indentation level (default: 4)",
    )
    p.add_argument(
        "--keyword-case",
        choices=["upper", "lower"],
        default="upper",
        help="Case for COBOL keywords (default: upper)",
    )
    p.add_argument(
        "--identifier-case",
        choices=["preserve", "upper", "lower"],
        default="preserve",
        help="Case for user-defined identifiers (default: preserve)",
    )
    p.add_argument(
        "--line-length",
        type=int,
        default=72,
        metavar="N",
        help="Maximum line length before wrapping (default: 72)",
    )
    p.add_argument(
        "--check",
        action="store_true",
        help="Exit with code 1 if formatting would change the file (no write)",
    )
    p.add_argument(
        "-i",
        "--in-place",
        action="store_true",
        help="Rewrite the input file atomically in place",
    )
    p.add_argument(
        "--allow-lossy",
        action="store_true",
        help=(
            "Allow --in-place rewriting even when AST-based formatting would "
            "drop or alter comments, compiler directives, COPY statements, "
            "EXEC SQL INCLUDE, or partially modeled sections"
        ),
    )
    p.add_argument(
        "--diff",
        action="store_true",
        help="Show a unified diff between original and formatted output",
    )
    _add_output_arg(p)
    p.set_defaults(func=_cmd_format)


def _validate_mode_flags(args: argparse.Namespace) -> None:
    if args.in_place and args.output:
        _fail("Cannot combine --in-place with --output/-o")
    if args.in_place and args.check:
        _fail("Cannot combine --in-place with --check")
    if args.diff and args.in_place:
        _fail("Cannot combine --diff with --in-place")
    if args.diff and args.output:
        _fail("Cannot combine --diff with --output/-o")


def _unified_diff_text(filename: str, original: str, formatted: str) -> str:
    orig_lines = split_source_lines(original, keepends=True)
    fmt_lines = split_source_lines(formatted, keepends=True)
    return "".join(
        difflib.unified_diff(
            orig_lines,
            fmt_lines,
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
        )
    )


def _normalized_equal(original: str, formatted: str) -> bool:
    return split_source_lines(original) == split_source_lines(formatted)


def _resolve_write_codec(raw_bytes: bytes, codec: str) -> tuple[str, bytes]:
    if codec == "utf-16":
        if raw_bytes.startswith(b"\xfe\xff"):
            return "utf-16-be", b"\xfe\xff"
        if raw_bytes.startswith(b"\xff\xfe"):
            return "utf-16-le", b"\xff\xfe"
    if codec == "ascii":
        return "utf-8", b""
    return codec, b""


def _detect_raw_newline(raw_bytes: bytes, codec: str) -> str:
    if is_ebcdic_codec(codec):
        if b"\r\x15" in raw_bytes:
            return "\r\x85"
        if b"\x15" in raw_bytes:
            return "\x85"
        return "\r\n" if b"\r\x25" in raw_bytes else "\n"
    raw_decoded = raw_bytes.decode(codec, errors="replace")
    if "\r\n" in raw_decoded:
        return "\r\n"
    if "\r" in raw_decoded:
        return "\r"
    return "\n"


def _inspect_raw_file(path: str, explicit_encoding: str | None) -> _RawFileInfo:
    file_path = Path(path)
    raw_bytes = file_path.read_bytes()
    codec = (
        explicit_encoding
        if explicit_encoding and explicit_encoding != "auto"
        else detect_file_encoding(file_path)
    )
    write_encoding, bom_prefix = _resolve_write_codec(raw_bytes, codec)
    newline = _detect_raw_newline(raw_bytes, codec)
    decoded_text = decode_source(
        raw_bytes,
        encoding=explicit_encoding,
        source_label=str(file_path),
    )
    preprocessed = preprocessors.apply(file_path, decoded_text)
    return _RawFileInfo(
        decoded_text=decoded_text,
        encoding=write_encoding,
        newline=newline,
        bom_prefix=bom_prefix,
        preprocessed_changed=(preprocessed != decoded_text),
    )


def _strip_quoted_literals(line: str) -> str:
    out: list[str] = []
    quote: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote is not None:
            if ch == quote:
                if i + 1 < n and line[i + 1] == quote:
                    i += 2
                    continue
                quote = None
            out.append(" ")
        elif ch in ("'", '"'):
            quote = ch
            out.append(" ")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _classify_source_line(
    line: str, *, is_fixed: bool, debug_lines: bool
) -> tuple[str | None, bool, bool]:
    """Return ``(code_without_comments_or_None, has_comment, has_directive)``."""
    stripped_full = line.strip()
    if _STAR_DIRECTIVE_RE.match(stripped_full):
        return None, False, True
    if is_fixed and len(line) >= 7:
        ind = line[6]
        if ind in ("*", "/"):
            return None, True, False
        if ind in ("D", "d") and not debug_lines:
            return None, True, False
        code = line[7:72]
    else:
        code = line
    unquoted = _strip_quoted_literals(code)
    has_comment = False
    comment_pos = unquoted.find("*>")
    if comment_pos != -1:
        has_comment = True
        code = code[:comment_pos]
        unquoted = unquoted[:comment_pos]
    has_directive = bool(
        _DIRECTIVE_LINE_RE.match(code.strip())
        or _DIRECTIVE_LINE_RE.match(stripped_full)
    )
    return unquoted, has_comment, has_directive


def _scan_source_lossy_reasons(
    decoded_text: str, *, is_fixed: bool, debug_lines: bool
) -> list[str]:
    has_comments = False
    has_directives = False
    code_chunks: list[str] = []
    for line in split_source_lines(decoded_text):
        code, line_comment, line_directive = _classify_source_line(
            line, is_fixed=is_fixed, debug_lines=debug_lines
        )
        has_comments = has_comments or line_comment
        has_directives = has_directives or line_directive
        if code:
            code_chunks.append(code)
    reasons: list[str] = []
    if has_comments:
        reasons.append("comments")
    if has_directives:
        reasons.append("compiler directives")
    code_blob = " ".join(code_chunks)
    if _COPY_WORD_RE.search(code_blob):
        reasons.append("COPY statements")
    if _EXEC_SQL_INCLUDE_RE.search(code_blob):
        reasons.append("EXEC SQL INCLUDE directives")
    return reasons


def _iter_all_units(root: CobolProgram) -> list[CobolProgram]:
    units: list[CobolProgram] = []
    seen: set[int] = set()
    stack: list[CobolProgram] = [root]
    while stack:
        unit = stack.pop()
        if id(unit) in seen:
            continue
        seen.add(id(unit))
        units.append(unit)
        stack.extend(reversed(unit.contained_programs))
    return units


def _has_ambiguous_next_sentence(unit: CobolProgram) -> bool:
    from ...generators._format_stmts import _starts_open_next_sentence

    proc = unit.procedure_division
    if proc is None:
        return False
    paragraphs = list(proc.paragraphs)
    for sec in proc._sections.values():
        paragraphs.extend(sec.paragraphs)
    for para in paragraphs:
        stmts = para.statements
        for idx, stmt in enumerate(stmts):
            if idx < len(stmts) - 2 and _starts_open_next_sentence(stmt):
                return True
    return False


def _unit_has_copy_statement(unit: CobolProgram) -> bool:
    for div in unit.divisions:
        for child in getattr(div, "children", []):
            if isinstance(child, CopyStatement):
                return True
        for sec in div._sections.values():
            if any(isinstance(c, CopyStatement) for c in sec.children):
                return True
            for para in sec.paragraphs:
                if any(isinstance(s, CopyStatement) for s in para.statements):
                    return True
        for para in div.paragraphs:
            if any(isinstance(s, CopyStatement) for s in para.statements):
                return True
    return False


def _scan_ast_and_result_lossy_reasons(result: Any) -> list[str]:
    reasons: list[str] = []
    if getattr(result, "copybook_dependencies", None):
        reasons.append("COPY statements")
    warnings = [
        str(w)
        for w in getattr(result, "warnings", None) or []
        if not str(w).startswith("Compilation unit contains ")
    ]
    if warnings:
        if any("copy" in w.lower() for w in warnings):
            reasons.append("COPY statements")
        reasons.append("parser warnings")
    ast = result.ast
    if ast is None:
        return reasons
    for unit in _iter_all_units(ast):
        data_div = unit.data_division
        if data_div is not None:
            if "SCREEN" in data_div._sections:
                reasons.append("SCREEN SECTION")
            rpt = data_div._sections.get("REPORT")
            if rpt is not None and any(
                isinstance(c.get_metadata("rd_clauses"), dict)
                and bool(c.get_metadata("rd_clauses").get("raw"))
                for c in rpt.children
                if hasattr(c, "get_metadata")
            ):
                reasons.append("REPORT SECTION (unparsed RD clauses)")
        if _unit_has_copy_statement(unit):
            reasons.append("COPY statements")
        if _has_ambiguous_next_sentence(unit):
            reasons.append("NEXT SENTENCE multi-statement sentence boundaries")
    return reasons


def _detect_lossy_reasons(
    args: argparse.Namespace, decoded_text: str, result: Any
) -> list[str]:
    source_fmt = str(getattr(args, "source_format", "auto"))
    if source_fmt == "fixed":
        is_fixed = True
    elif source_fmt == "free":
        is_fixed = False
    else:
        is_fixed = detect_fixed_format(decoded_text)
    debug_lines = bool(getattr(args, "debug_lines", False))
    reasons = _scan_source_lossy_reasons(
        decoded_text, is_fixed=is_fixed, debug_lines=debug_lines
    )
    reasons.extend(_scan_ast_and_result_lossy_reasons(result))
    return list(dict.fromkeys(reasons))


def _write_in_place(path: str, formatted: str, info: _RawFileInfo) -> None:
    text = formatted.replace("\n", info.newline) if info.newline != "\n" else formatted
    try:
        data = info.bom_prefix + text.encode(info.encoding)
    except (LookupError, UnicodeEncodeError) as exc:
        _fail(f"Cannot encode formatted output for {path} as {info.encoding}: {exc}")
    try:
        atomic_write.write_bytes(path, data)
    except OSError as exc:
        _fail(f"Cannot write {path}: {exc}")


def _resolve_output_encoding(file_path: str, explicit_encoding: str | None) -> str:
    if not explicit_encoding:
        return "utf-8"
    if explicit_encoding.lower() == "auto":
        detected = detect_file_encoding(Path(file_path))
        return "utf-8" if detected == "ascii" else detected
    return explicit_encoding


def _handle_in_place(args: argparse.Namespace, formatted: str, result: Any) -> None:
    info = _inspect_raw_file(args.file, getattr(args, "encoding", None))
    if info.preprocessed_changed:
        _fail(
            f"Refusing --in-place format of {args.file}: "
            "lucille.toml source preprocessors transformed the source buffer."
        )
    if not getattr(args, "allow_lossy", False):
        reasons = _detect_lossy_reasons(args, info.decoded_text, result)
        if reasons:
            detail = ", ".join(reasons)
            _fail(
                f"Refusing --in-place format of {args.file} because AST-based "
                f"formatting would drop or alter: {detail}. "
                "Pass --allow-lossy to proceed anyway."
            )
    _write_in_place(args.file, formatted, info)


def _cmd_format(args: argparse.Namespace) -> None:
    """Execute ``lu cobol format``."""
    from ...generators.formatter import FormatOptions, format_program

    _validate_mode_flags(args)

    try:
        options = FormatOptions(
            style=args.style,
            indent=args.indent,
            keyword_case=args.keyword_case,
            identifier_case=args.identifier_case,
            line_length=args.line_length,
        )
    except ValueError as exc:
        _fail(str(exc))

    result, _prof = _do_parse(args)
    if result.ast is None or result.errors:
        error_lines = [str(e) for e in result.errors]
        _fail(f"Parse failed for {args.file}\n" + "\n".join(error_lines))

    formatted = format_program(result.ast, options)

    if args.diff or args.check:
        original = _read_source(args.file, encoding=getattr(args, "encoding", None))
        changed = not _normalized_equal(original, formatted)
        if args.diff and changed:
            sys.stdout.write(_unified_diff_text(args.file, original, formatted))
        if args.check:
            raise SystemExit(FINDINGS if changed else OK)
        if args.diff:
            return

    if args.in_place:
        _handle_in_place(args, formatted, result)
        return

    if args.output:
        encoding = _resolve_output_encoding(args.file, getattr(args, "encoding", None))
        try:
            atomic_write.write_text(
                args.output, formatted, encoding=encoding, newline="\n"
            )
        except (OSError, LookupError, UnicodeEncodeError) as exc:
            _fail(f"Cannot write output file {args.output}: {exc}")
        return

    sys.stdout.write(formatted)
