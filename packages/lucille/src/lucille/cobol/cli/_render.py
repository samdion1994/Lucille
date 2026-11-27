"""Text rendering shared by every subcommand that prints a result as text.

One layout everywhere: a title line naming the command and the program (and
its file), underlined; the result as indented ``key: value`` lines, a
location as ``file:line``; then cut lists; then the caveats block
(:func:`~lucille.cobol.analysis.caveats.caveats_text`) at the end. The
question subcommands render the MCP envelope with :func:`render_text`; any
other report printed with ``--format text`` and no renderer of its own goes
through :func:`render_report_text`.
"""

from __future__ import annotations

import textwrap
from typing import Any

from ..analysis.caveats import caveats_text

_WIDTH = 100


def _location(value: Any) -> str | None:
    """``file:line`` for a location dict, else None."""
    if isinstance(value, dict) and "file" in value and "line" in value:
        return f"{value['file']}:{value['line']}"
    return None


def _scalar(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _lines(value: Any, indent: int) -> list[str]:
    """*value* (a dict or list from an answer) as indented text lines."""
    pad = "  " * indent
    out: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            loc = _location(item)
            if loc is not None:
                out.append(f"{pad}{key}: {loc}")
            elif _is_scalar(item):
                out.append(f"{pad}{key}: {_scalar(item)}")
            elif isinstance(item, (list, dict)) and not item:
                continue
            elif isinstance(item, list) and all(_is_scalar(i) for i in item):
                joined = ", ".join(_scalar(i) for i in item)
                if len(pad) + len(key) + len(joined) + 2 <= _WIDTH:
                    out.append(f"{pad}{key}: {joined}")
                elif all(isinstance(i, int) and not isinstance(i, bool) for i in item):
                    # Line numbers: wrapped, not one to a line.
                    out.append(f"{pad}{key}:")
                    out.extend(
                        textwrap.wrap(
                            joined,
                            _WIDTH,
                            initial_indent=pad + "  ",
                            subsequent_indent=pad + "  ",
                        )
                    )
                else:
                    out.append(f"{pad}{key}:")
                    out.extend(f"{pad}  - {_scalar(i)}" for i in item)
            else:
                out.append(f"{pad}{key}:")
                out.extend(_lines(item, indent + 1))
    elif isinstance(value, list):
        for item in value:
            out.extend(_list_item(item, indent))
    else:
        out.append(f"{pad}{_scalar(value)}")
    return out


def _list_item(item: Any, indent: int) -> list[str]:
    """One list entry: ``- file:line  text`` when it has a location and a
    text, its other keys indented under it."""
    pad = "  " * indent
    if not isinstance(item, dict):
        if isinstance(item, list):
            return [f"{pad}-", *_lines(item, indent + 1)]
        return [f"{pad}- {_scalar(item)}"]
    rest = dict(item)
    head: list[str] = []
    loc = _location(rest.get("location"))
    if loc is not None:
        rest.pop("location")
        head.append(loc)
    for key in (
        "text",
        "message",
        "name",
        "field",
        "program",
        "job",
        "path",
        "program_name",
    ):
        if _is_scalar(rest.get(key)) and rest.get(key) is not None:
            head.append(_scalar(rest.pop(key)))
            break
    if not head:
        lines = _lines(rest, indent + 1)
        if not lines:
            return [f"{pad}-"]
        return [f"{pad}- {lines[0].lstrip()}", *lines[1:]]
    return [f"{pad}- {'  '.join(head)}", *_lines(rest, indent + 1)]


def _slice_lines(answer: dict[str, Any]) -> list[str]:
    """The slice as a listing: each paragraph, then its statements as
    ``file:line  [role]  text`` with their flows under them."""
    out: list[str] = []
    for paragraph in answer.get("paragraphs", ()):
        out.append(f"{paragraph.get('paragraph') or '(no paragraph)'}:")
        for row in paragraph.get("statements", ()):
            loc = _location(row.get("location")) or "-"
            out.append(f"  {loc}  [{row.get('role', '')}]  {row.get('text', '')}")
            out.extend(f"      {flow}" for flow in row.get("flows", ()))
    return out


def render_text(title: str, result: dict[str, Any]) -> str:
    """*result* (a tool's envelope) as text: a title line naming the
    program, the answer, then cuts, the legend and the caveats block."""
    answer = dict(result.get("answer") or {})
    program = result.get("program") or {}
    heading = title
    if program.get("program_id") and program.get("file"):
        heading += f" -- {program['program_id']} ({program['file']})"
    elif program.get("program_id") or program.get("file"):
        heading += f" -- {program.get('program_id') or program.get('file')}"
    out = [heading, "=" * min(len(heading), _WIDTH)]
    legend = answer.pop("legend", None)
    listing: list[str] = []
    if title.startswith("slice") and "paragraphs" in answer:
        listing = _slice_lines(answer)
        answer.pop("paragraphs")
    out.extend(_lines(answer, 0))
    if listing:
        out.append("statements:")
        out.extend(f"  {line}" for line in listing)
    truncated = result.get("truncated") or []
    if truncated:
        out.append("")
        cuts = ", ".join(
            f"{t.get('field')} ({t.get('shown')} of {t.get('total')})"
            for t in truncated
        )
        out.extend(
            textwrap.wrap(
                f"Lists cut (raise --limit for more): {cuts}",
                _WIDTH,
                subsequent_indent="  ",
            )
        )
    if legend:
        out.append("")
        out.extend(textwrap.wrap(f"Legend: {legend}", _WIDTH, subsequent_indent="  "))
    out.extend(caveats_text(result.get("caveats")))
    return "\n".join(out)


#: Keys of a CLI report that identify it or that the text layout places
#: itself, so the generic body skips them.
_HEADER_KEYS = ("source_file", "program_id", "program_units", "caveats", "profiling")


#: Keys a CLI location dict holds; one holding a ``line`` and nothing else
#: renders as ``file:line`` like an MCP location.
_LOCATION_KEYS = frozenset(
    {
        "file",
        "line",
        "column",
        "length",
        "end_line",
        "end_column",
        "origin_file",
        "origin_line",
        "origin_column",
    }
)


def _cite(value: Any, default_file: str | None) -> Any:
    """*value* with every location dict turned into ``{"file", "line"}``:
    the file and line it really came from (``origin_*`` after copybook
    expansion), else the report's own file."""
    if isinstance(value, list):
        return [_cite(item, default_file) for item in value]
    if not isinstance(value, dict):
        return value
    line = value.get("line")
    if isinstance(line, int) and value.keys() <= _LOCATION_KEYS:
        file = value.get("origin_file") or value.get("file") or default_file
        if file:
            return {"file": file, "line": value.get("origin_line") or line}
        return f"line {line}"
    return {key: _cite(item, default_file) for key, item in value.items()}


def render_report_text(command: str, data: Any) -> str:
    """A CLI report (the dict ``--format json`` prints) as text, in the
    layout of :func:`render_text`: ``<command> -- <program_id> (<file>)``,
    the report's other keys, then its ``caveats`` block."""
    if not isinstance(data, dict):
        return "\n".join([command, "=" * len(command), *_lines(data, 0)])
    program = {"program_id": data.get("program_id"), "file": data.get("source_file")}
    source = data.get("source_file")
    envelope: dict[str, Any] = {
        "answer": {
            k: _cite(v, source) for k, v in data.items() if k not in _HEADER_KEYS
        },
        "caveats": data.get("caveats"),
        "program": program,
    }
    units = data.get("program_units")
    if units:
        envelope["answer"] = {"program_units": units, **envelope["answer"]}
    return render_text(command, envelope)
