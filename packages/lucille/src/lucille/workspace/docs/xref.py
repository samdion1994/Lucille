"""The cross-reference pages of ``lu docs``: ``data.md`` and ``copybooks.md``.

A program page says which data a program uses; these say the reverse, for
the whole checkout:

- ``data.md``: every dataset, table, view, CICS file and IMS segment with
  the jobs and programs that read it and the ones that write it (for a
  dataset a CSD defines as a CICS file, the online programs using that
  file). Temporary
  datasets (``&&NAME``) and load libraries are left out, as are COBOL file
  names, which belong to one program.
- ``copybooks.md``: every copybook with its file and the members that
  include it, then the copybooks something includes that the scan did not
  find.

Neither is written when it would be empty.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from lucille.workspace.docs.book import PROGRAM_KINDS, Book, Link
from lucille.workspace.docs.markdown import (
    COPYBOOKS_PAGE,
    DATA_PAGE,
    LIBRARY_DDS,
    MARKER,
    STEP_DATA,
    code,
    command_use,
    count,
    data_use,
    dataset_label,
    href,
    is_step_data,
    listed,
    ref,
    table,
)

#: Members a cell names before "+N more".
USERS_LISTED = 15

_SECTIONS = {
    "dataset": "Datasets",
    "table": "Tables",
    "view": "Views",
    "CICS file": "CICS files",
    "IMS segment": "IMS segments",
}


def _uses(
    link: Link, dd_uses: dict[tuple[str, str], set[str]]
) -> list[tuple[str, str]]:
    """What a connection uses and how, when it belongs on the data page. A
    job step's use is what its program does with the DD where the scan knows
    it (*dd_uses*, ``Book.dd_uses`` of the job), else what the DISP says."""
    if is_step_data(link):
        detail = link.detail
        if detail.get("temporary") or detail.get("ddname") in LIBRARY_DDS:
            return []
        by_command = command_use(link)
        if by_command:
            # a DEFINE makes the dataset; a DELETE neither reads nor writes it
            how = "writes" if by_command == "defines" else by_command
            return [("dataset", how)] if how != "deletes" else []
        key = (str(detail.get("step", "")), str(detail.get("ddname", "")))
        hows = dd_uses.get(key)
        return [("dataset", how) for how in sorted(hows or {STEP_DATA[link.type]})]
    use = data_use(link)
    if use is None or use[0] == "file":
        return []
    return [use]


def data_users(book: Book) -> dict[tuple[str, str], dict[str, dict[int, None]]]:
    """``(kind, name)`` -> the files reading it and the files writing it."""
    found: dict[tuple[str, str], dict[str, dict[int, None]]] = defaultdict(
        lambda: {"reads": {}, "writes": {}}
    )
    online: list[tuple[str, str]] = []
    for source, links in list(book.out.items()):
        member = book.members.get(source)
        steps = any(is_step_data(link) for link in links)
        dd_uses = book.dd_uses(member) if member and steps else {}
        for link in links:
            if link.source_kind == "cics_file" and link.target_kind == "dataset":
                online.append((link.source_name, dataset_label(link.target)))
                continue
            for kind, how in _uses(link, dd_uses):
                side = "writes" if how == "writes" else "reads"
                name = dataset_label(link.target) if kind == "dataset" else link.target
                if kind == "dataset" and "&" in name:
                    continue  # a PROC symbolic left unresolved names no dataset
                found[kind, name][side][source] = None
    # A dataset a CSD defines as a CICS file is read and written by the
    # online programs using that file, not by the CSD member.
    for cics_file, dataset in online:
        users = found.get(("CICS file", cics_file))
        for side in ("reads", "writes"):
            found["dataset", dataset][side].update(users[side] if users else {})
    return found


def _members(book: Book, page: str, ids: dict[int, None]) -> str:
    members = sorted(
        (book.members[i] for i in ids),
        key=lambda m: (m.kind not in PROGRAM_KINDS, m.name, m.path),
    )
    refs = []
    for member in members:
        label = ref(book, page, member.id, member.name)
        # a job and the program it runs often share a name
        refs.append(
            label if member.kind in PROGRAM_KINDS else f"{label} ({member.kind})"
        )
    return listed(refs, USERS_LISTED)


def data_page(book: Book) -> str:
    """``data.md``; '' when nothing scanned uses any data."""
    users = data_users(book)
    if not users:
        return ""
    lines = [
        MARKER,
        "",
        "# Data",
        "",
        f"[Index]({href(DATA_PAGE, 'index.md')}) · every dataset, table and file "
        "the scan saw, with the jobs and programs that read it and the ones "
        "that write it. Something written and never read, or read and never "
        "written, comes from or goes to outside this checkout.",
        "",
    ]
    for kind, title in _SECTIONS.items():
        names = sorted(name for found, name in users if found == kind)
        if not names:
            continue
        rows = [
            (
                code(name),
                _members(book, DATA_PAGE, users[kind, name]["reads"]),
                _members(book, DATA_PAGE, users[kind, name]["writes"]),
            )
            for name in names
        ]
        head = (title[:-1], "Read by", "Written by")
        lines += [f"## {title}", "", *table(head, rows)]
    return "\n".join(lines)


def _includers(book: Book, links: Iterable[Link]) -> dict[int, None]:
    return {link.source: None for link in links if link.type == "includes"}


def _missing(book: Book) -> dict[str, dict[int, None]]:
    """The copybooks something includes that no scanned file answers to."""
    found: dict[str, dict[int, None]] = defaultdict(dict)
    for source, links in list(book.out.items()):
        for link in links:
            if (
                link.type == "includes"
                and link.target_kind == "copybook"
                and link.resolution == "unresolved"
            ):
                found[link.target][source] = None
    return found


def copybooks_page(book: Book) -> str:
    """``copybooks.md``; '' when the scan holds no copybook."""
    books = [m for m in book.members.values() if m.kind == "copybook"]
    missing = _missing(book)
    if not books and not missing:
        return ""
    lines = [
        MARKER,
        "",
        "# Copybooks",
        "",
        f"[Index]({href(COPYBOOKS_PAGE, 'index.md')}) · every copybook with the "
        "members that include it: what to look at before changing one.",
        "",
    ]
    rows = []
    for member in sorted(books, key=lambda m: (m.name.upper(), m.path)):
        users = _includers(book, book.into.get(member.id, ()))
        used = _members(book, COPYBOOKS_PAGE, users) if users else "nothing scanned"
        rows.append((code(member.name), code(member.path), len(users), used))
    if rows:
        lines += table(("Copybook", "File", "Users", "Included by"), rows)
    if missing:
        lines += [
            "## Not in the scan",
            "",
            f"{count(len(missing), 'copybook')} something includes but no scanned "
            "file answers to. The programs below were read without them.",
            "",
        ]
        gaps = [
            (code(name), _members(book, COPYBOOKS_PAGE, missing[name]))
            for name in sorted(missing)
        ]
        lines += table(("Copybook", "Included by"), gaps)
    return "\n".join(lines)
