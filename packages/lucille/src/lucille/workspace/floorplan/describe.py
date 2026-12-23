"""Worksheets for the agent that names the map (``lu floorplan describe``).

For each part holding files or transactions that ``descriptions/*.json``
does not describe yet, ``<out>/.cache/worksheets/<key>.md`` digests each
one (its kind, size, header comments, what it calls, copies and runs, what
calls or runs it, the tables, datasets and IMS segments it uses) and
``<out>/descriptions/<key>.json`` gets an empty entry for it to fill in.
Entries already in that file are kept. Run again after filling them in and
only what is still missing is listed.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.paths import is_within_directory
from lucille.workspace.floorplan.architecture import Descriptions
from lucille.workspace.floorplan.scan_data import ScanData, ScanFile, ScanLink

#: Header comment lines quoted per file, at most.
MAX_COMMENTS = 10
#: Lines read from the top of a file for its header comments.
HEAD_LINES = 120
#: Names listed per connection kind, at most.
MAX_NAMES = 12

_OUT_KINDS = {
    "calls": "Calls",
    "executes": "Runs",
    "includes": "Copies",
    "reads_table": "Reads tables",
    "writes_table": "Writes tables",
    "uses_ims_segment": "IMS segments",
    "creates_dataset": "Creates datasets",
    "depends_on_dataset": "Reads datasets",
    "COBOL_DATASET_READS": "Reads datasets",
    "COBOL_DATASET_WRITES": "Writes datasets",
    "reads_file": "Reads files",
    "writes_file": "Writes files",
}
_IN_KINDS = {"calls": "Called by", "executes": "Run by", "includes": "Copied by"}


@dataclass
class Worksheet:
    """One part's worksheet: what it lists and where it was written."""

    key: str
    node: str
    files: list[str] = field(default_factory=list)
    routes: list[str] = field(default_factory=list)
    #: Described files whose source changed since, listed for review.
    review: list[str] = field(default_factory=list)


def header_comments(text: str) -> list[str]:
    """The comment lines near the top of a member: COBOL ``*`` / ``/`` in
    column 7, JCL ``//*``, PL/I, REXX and assembler block or ``*`` comments."""
    from lucille.core.lines import split_source_lines

    out = []
    for line in split_source_lines(text)[:HEAD_LINES]:
        stripped = line.rstrip()
        seq = stripped[:6].strip()
        if stripped.startswith("//*"):
            body = stripped[3:].rstrip("/")  # a boxed comment ends ``*//``
        elif len(stripped) > 6 and stripped[6] in "*/" and (not seq or seq.isdigit()):
            body = stripped[7:72]
        elif stripped.startswith(("*", "/*")):
            body = stripped.lstrip("/*").rstrip("*/")
        else:
            continue
        body = body.strip(" *-=")
        if body:
            out.append(body)
        if len(out) >= MAX_COMMENTS:
            break
    return out


def _names(links: list[ScanLink], by_id: dict[int, ScanFile], inbound: bool) -> str:
    seen: dict[str, None] = {}
    for link in links:
        if inbound:
            source = by_id.get(link.source_id)
            step = link.detail.get("step")
            name = f"{source.path}" + (f" ({step})" if step else "") if source else ""
        else:
            missing = link.resolution == "unresolved" and link.target_kind in (
                "program",
                "copybook",
            )
            name = link.target_name + (" (not in the repository)" if missing else "")
        if name:
            seen[name] = None
    names = list(seen)
    more = f", and {len(names) - MAX_NAMES} more" if len(names) > MAX_NAMES else ""
    return ", ".join(names[:MAX_NAMES]) + more


def _digest(
    file: ScanFile,
    entry: dict[str, Any],
    out_links: list[ScanLink],
    in_links: list[ScanLink],
    by_id: dict[int, ScanFile],
    root: Path,
) -> list[str]:
    from lucille.core.source_io import read_source

    lines = [f"### {file.path}", "", f"- What: {entry['d']} {entry['loc']} lines."]
    try:
        text = read_source(root / file.path)
    except OSError:
        text = ""
    comments = header_comments(text)
    if comments:
        lines.append("- Header comments: " + " / ".join(comments))
    by_kind: dict[str, list[ScanLink]] = defaultdict(list)
    for link in out_links:
        if link.type in _OUT_KINDS:
            by_kind[_OUT_KINDS[link.type]].append(link)
    lines += [f"- {k}: {_names(v, by_id, False)}" for k, v in by_kind.items()]
    by_kind = defaultdict(list)
    for link in in_links:
        if link.type in _IN_KINDS:
            by_kind[_IN_KINDS[link.type]].append(link)
    lines += [f"- {k}: {_names(v, by_id, True)}" for k, v in by_kind.items()]
    return [*lines, ""]


def _route_digest(route: dict[str, Any]) -> list[str]:
    return [f"### TRAN {route['p']}", "", f"- What: {route['d']}", ""]


def _key(node_id: str) -> str:
    return node_id.replace("/", "_")


def check_safe_path(path: Path, out: Path) -> None:
    """Refuse symlinks or escapes anywhere below *out*."""
    try:
        rel = path.relative_to(out)
    except ValueError as exc:
        raise OSError(f"path escapes {out}: {path}") from exc
    cur = out
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise OSError(f"refusing to follow symlink under {out}: {rel}")
    if not is_within_directory(path, out):
        raise OSError(f"path escapes {out}: {rel}")


def _skeleton(
    path: Path, files: list[str], routes: list[str], *, out: Path | None = None
) -> None:
    if out is not None:
        check_safe_path(path, out)
    try:
        current = json.loads(path.read_text("utf-8-sig")) if path.is_file() else {}
    except ValueError:
        current = {}
    if not isinstance(current, dict):
        current = {}
    for section, keys in (("files", files), ("routes", routes)):
        entries = current.get(section)
        if not isinstance(entries, dict):
            entries = current[section] = {}
        for key in keys:
            entries.setdefault(key, {"name": "", "d": ""})
    path.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", "utf-8")


def _write_sheet_files(
    out: Path,
    labels: dict[str, str],
    sheets: dict[str, Worksheet],
    bodies: dict[str, list[str]],
) -> None:
    folder = out / ".cache" / "worksheets"
    desc_dir = out / "descriptions"
    check_safe_path(folder, out)
    check_safe_path(desc_dir, out)
    for sheet in sheets.values():
        check_safe_path(folder / f"{sheet.key}.md", out)
        check_safe_path(desc_dir / f"{sheet.key}.json", out)
    folder.mkdir(parents=True, exist_ok=True)
    desc_dir.mkdir(parents=True, exist_ok=True)
    for node, sheet in sheets.items():
        head = [
            f"# Worksheet: {labels.get(node, node)} ({node})",
            "",
            f"Fill in descriptions/{sheet.key}.json: for each entry a short "
            '"name" and a one-sentence "d" saying what it does today.',
            "",
        ]
        (folder / f"{sheet.key}.md").write_text("\n".join(head + bodies[node]), "utf-8")
        _skeleton(desc_dir / f"{sheet.key}.json", sheet.files, sheet.routes, out=out)


def write_worksheets(
    graph: dict[str, Any],
    scan: ScanData,
    found: Descriptions,
    root: Path,
    out: Path,
    review: Iterable[str] = (),
) -> list[Worksheet]:
    """Write a worksheet and skeleton for every part with something left to
    describe, or a described file in *review* (its source changed since);
    returns them, in part order."""
    again = set(review)
    by_id = {f.id: f for f in scan.files}
    by_path = {f.path: f for f in scan.files}
    out_links: dict[int, list[ScanLink]] = defaultdict(list)
    in_links: dict[int, list[ScanLink]] = defaultdict(list)
    for link in scan.links:
        out_links[link.source_id].append(link)
        if link.target_id is not None:
            in_links[link.target_id].append(link)
    sheets: dict[str, Worksheet] = {}
    bodies: dict[str, list[str]] = defaultdict(list)
    for entry in graph["files"]:
        known = found.files.get(entry["p"])
        if known and entry["p"] not in again:
            continue
        sheet = sheets.setdefault(entry["n"], Worksheet(_key(entry["n"]), entry["n"]))
        (sheet.review if known else sheet.files).append(entry["p"])
        file = by_path[entry["p"]]
        digest = _digest(
            file, entry, out_links[file.id], in_links[file.id], by_id, root
        )
        if known:
            digest.insert(
                3,
                f"- Described as: {known['d']} (the member changed since: fix its "
                "entry in descriptions/ if this is no longer right)",
            )
        bodies[entry["n"]] += digest
    owner = {f["p"]: f["n"] for f in graph["files"]}
    for route in graph["routes"]:
        key = f"TRAN {route['p']}"
        if key in found.routes:
            continue
        node = owner[route["f"]]
        sheets.setdefault(node, Worksheet(_key(node), node)).routes.append(key)
        bodies[node] += _route_digest(route)
    labels = {n["id"]: n["label"] for n in graph["nodes"]}
    _write_sheet_files(out, labels, sheets, bodies)
    return list(sheets.values())
