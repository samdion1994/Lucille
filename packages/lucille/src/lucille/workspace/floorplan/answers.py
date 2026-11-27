"""What the served map does with an Ask bar answer before showing it.

- **Ids** (:func:`fix_ids`): an id the map does not have (``r:CAUP`` for
  transaction CAUP, a made-up path) is mapped to the real one when it can
  be (a transaction name, a member path, a member name met once), else
  dropped from the cards and steps and shown as plain text in the answer.
- **Facts** (:func:`check_facts`): each ``{subject, relation, object}`` the
  answer lists is looked up in the scan; the answer then ends with a line
  saying how many the scan has, and naming those it does not.
- **Saved answers** (:class:`AnswerCache`): an answer is kept under a key
  made of everything that shaped it (the question, the instructions with
  their scan facts, the schema, the map, the engine and model), so the same
  question on the same scan gets the same answer at once. Follow-ups (asked
  in a conversation) are never saved.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from lucille.workspace.floorplan import saved
from lucille.workspace.floorplan.query import GraphQuery
from lucille.workspace.floorplan.scan_facts import RELATIONS, ScanFacts

#: Facts checked per answer, at most.
MOST_FACTS = 30
#: The answers folder, under the map's ``.cache``.
ANSWERS = Path(".cache") / "answers"
_INLINE = re.compile(r"\[\[([^\]]+)\]\]")
#: Bumped when what is saved, or how answers are checked, changes.
CACHE_VERSION = 1


def _member_ids(query: GraphQuery) -> dict[str, list[str]]:
    by_name: dict[str, list[str]] = {}
    for path, file in query.files.items():
        by_name.setdefault(str(file.get("name", "")).upper(), []).append("f:" + path)
        stem = Path(path).stem.upper()
        if stem != str(file.get("name", "")).upper():
            by_name.setdefault(stem, []).append("f:" + path)
    return by_name


class IdFixer:
    """Maps the ids an answer uses to ids the map has."""

    def __init__(self, query: GraphQuery) -> None:
        self.query = query
        self.names = _member_ids(query)

    def fix(self, item: str) -> str | None:
        """The map's id for *item*, or None."""
        item = str(item or "").strip()
        if self.query.exists(item):
            return item
        bare = re.sub(r"^[fnr]:", "", item)
        for guess in (item, bare, f"TRAN {bare}"):
            found = self.query.norm_id(guess)
            if self.query.exists(found):
                return found
        same = self.names.get(Path(bare).stem.upper(), [])
        return same[0] if len(same) == 1 else None


def _fix_list(rows: Any, fixer: IdFixer, dropped: list[str]) -> list[Any]:
    out: list[Any] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        real = fixer.fix(str(row.get("id", "")))
        if real is None:
            dropped.append(str(row.get("id", "")))
        elif real not in {r["id"] for r in out}:
            out.append({**row, "id": real})
    return out


def fix_ids(answer: dict[str, Any], query: GraphQuery) -> list[str]:
    """Put the map's ids in *answer* (cards, steps, inline ``[[id]]``) and
    drop those it has none for; the dropped ids, in order."""
    fixer = IdFixer(query)
    dropped: list[str] = []
    for key in ("items", "steps"):
        if key in answer:
            answer[key] = _fix_list(answer[key], fixer, dropped)

    def inline(m: re.Match[str]) -> str:
        real = fixer.fix(m.group(1))
        if real is None:
            dropped.append(m.group(1))
            return f"`{m.group(1)}`"
        return f"[[{real}]]"

    for key in ("answer", "description"):
        if isinstance(answer.get(key), str):
            answer[key] = _INLINE.sub(inline, answer[key])
    return list(dict.fromkeys(dropped))


def check_facts(answer: dict[str, Any], scan: ScanFacts) -> list[dict[str, Any]]:
    """Each fact *answer* lists, judged against the scan."""
    checks: list[dict[str, Any]] = []
    for fact in saved.as_list(answer.get("facts"))[:MOST_FACTS]:
        if not isinstance(fact, dict):
            continue
        subject, obj = str(fact.get("subject", "")), str(fact.get("object", ""))
        relation = str(fact.get("relation", "")).lower()
        if subject.strip() and obj.strip() and relation in RELATIONS:
            checks.append(scan.check(subject, relation, obj))
    return checks


def _claim(check: dict[str, Any]) -> str:
    return f"{check['subject']} {check['relation']} {check['object']}"


def check_note(checks: list[dict[str, Any]]) -> str:
    """The line an answer ends with: how many of its facts the scan has."""
    if not checks:
        return ""
    found = [c for c in checks if c["verdict"] == "found"]
    text = f"**Checked against the scan:** {len(found)} of {len(checks)} facts found."
    linked = [c for c in checks if c["verdict"] == "linked"]
    if linked:
        text += (
            " The scan links these another way: "
            + "; ".join(f"{_claim(c)} (scan: {c['row']['role']})" for c in linked)
            + "."
        )
    missing = [c for c in checks if c["verdict"] == "not_in_scan"]
    if missing:
        text += " Not in the scan: " + "; ".join(_claim(c) for c in missing) + "."
    return text


def review(
    answer: dict[str, Any], query: GraphQuery, scan: ScanFacts | None
) -> dict[str, Any]:
    """*answer* with the map's ids and, when there is a scan, its facts
    checked (``checked``) and the check line added to its text."""
    answer = dict(answer)
    dropped = fix_ids(answer, query)
    if dropped:
        answer["droppedIds"] = dropped
    checks = check_facts(answer, scan) if scan else []
    if checks:
        answer["checked"] = checks
        if isinstance(answer.get("answer"), str):
            answer["answer"] = answer["answer"].rstrip() + "\n\n" + check_note(checks)
    return answer


def normalize(question: str) -> str:
    """*question* as the cache compares it: case, spacing and the closing
    question mark do not matter."""
    return re.sub(r"\s+", " ", question).strip().rstrip("?").strip().lower()


class AnswerCache:
    """Answers kept in ``<out>/.cache/answers/<key>.json``."""

    def __init__(self, out: Path) -> None:
        self.folder = out / ANSWERS

    @staticmethod
    def key(parts: dict[str, Any]) -> str:
        """The key for an answer shaped by *parts* (the question already
        normalized)."""
        text = json.dumps({"v": CACHE_VERSION, **parts}, sort_keys=True)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]

    def get(self, key: str) -> dict[str, Any] | None:
        value = saved.read_json(self.folder / f"{key}.json")
        if isinstance(value, dict) and isinstance(value.get("answer"), dict):
            return dict(value["answer"])
        return None

    def put(self, key: str, question: str, answer: dict[str, Any], at: str) -> None:
        saved.write_json(
            self.folder / f"{key}.json",
            {"question": question, "at": at, "answer": answer},
        )
