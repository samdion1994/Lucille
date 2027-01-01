"""Business rules and complexity of a COBOL program, from the scan's parse.

``extract_program`` (``cobol.py``) hands its parse result here, and two of
lucille cobol's analyzers read the AST (lines stamped back to the files on
disk through the expansion's source map):

- ``BusinessRuleExtractor``: the validations and calculations, each as one
  plain sentence where the program says it itself (the message a validation
  shows: a ``MOVE`` or ``STRING`` of a literal, or ``SET`` of a condition
  name whose value is one, found in the rule's own branches or the rules
  nested in them), else the condition or formula as written (``from:
  code``). Decisions are counted, not listed. Rules in dead code are left
  out.
- ``ComplexityAnalyzer``: the highest and total cyclomatic complexity and
  the paragraph with the highest.

The scan stores them in ``business_rules`` and ``program_metrics``
(``store.py``); the floorplan map reads those tables.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from lucille.cobol import api as cobol_api

logger = logging.getLogger(__name__)

#: How deep the nested rules of a validation are searched for its message.
MESSAGE_DEPTH = 3
#: A COBOL literal; a quote inside it is written twice (``'CAN''T'``).
_QUOTED = re.compile(r"'((?:[^']|'')*)'" + r'|"((?:[^"]|"")*)"')
_WORDS = re.compile(r"[A-Za-z]{2,}")


def _unquote(found: re.Match[str]) -> str:
    """The text of a literal :data:`_QUOTED` matched, its doubled quotes
    made single."""
    if found.group(1) is not None:
        return found.group(1).replace("''", "'")
    return found.group(2).replace('""', '"')


def _sentence(text: str) -> str:
    """One line, no closing full stop, a capital first; a message the
    program shouts (all capitals) is put in sentence case."""
    text = re.sub(r"\s+", " ", text).strip().rstrip(".").strip()
    if text.isupper():
        text = text.lower()
    return text[:1].upper() + text[1:] if text else ""


def _is_message(text: str) -> bool:
    """A literal that reads as words to a person (two words or more), not
    a code or a fill value."""
    return len(_WORDS.findall(text)) >= 2


_SET_TO_TRUE = re.compile(r"\s+TO\s+TRUE\s*$", re.IGNORECASE)
_STRING_INTO = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|(?P<into>\s+INTO\s+)",
    re.IGNORECASE,
)


def _before_into(text: str) -> str:
    """The part of a STRING action before its ``INTO`` clause (outside quotes)."""
    for match in _STRING_INTO.finditer(text):
        if match.group("into") is not None:
            return text[: match.start()].strip()
    return text.strip()


def _strip_parens(text: str) -> str:
    """Replace ``(...)`` subscript groups, including nested parentheses, with spaces."""
    out: list[str] = []
    depth = 0
    quote = ""
    for ch in text:
        if quote:
            if ch == quote:
                quote = ""
        elif depth:
            if ch in ("'", '"'):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
        elif ch == "(":
            out.append(" ")
            depth = 1
        elif ch == ")":
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def _set_targets(head: str) -> list[str]:
    """Condition names in a ``SET ... TO TRUE`` target list, skipping
    ``OF`` / ``IN`` qualifier chains and subscripts."""
    cleaned = _strip_parens(head)
    targets: list[str] = []
    skip_qualifier = False
    for token in re.split(r"[\s,]+", cleaned.strip()):
        upper = token.upper()
        if not upper:
            continue
        if upper in ("OF", "IN"):
            skip_qualifier = True
            continue
        if skip_qualifier:
            skip_qualifier = False
            continue
        targets.append(upper)
    return targets


def _literal_message(action: str, names: dict[str, str]) -> str:
    """The message one action shows, or ""."""
    verb = action.split(" ", 1)[0].upper()
    if verb == "SET":
        to_true = _SET_TO_TRUE.search(action[4:])
        if to_true is None:
            return ""
        head = action[4 : 4 + to_true.start()]
        for target in _set_targets(head):
            value = names.get(target, "")
            if _is_message(value):
                return _sentence(value)
        return ""
    if verb == "MOVE":
        found = _QUOTED.match(action[5:].lstrip())
        if found and _is_message(_unquote(found)):
            return _sentence(_unquote(found))
    if verb == "STRING":
        body = _before_into(action[6:])
        text = "".join(_unquote(m) for m in _QUOTED.finditer(body))
        if not _is_message(text):
            return ""
        if not _QUOTED.match(body):  # starts with a field the program fills in
            rest = text.lstrip()
            if rest[:1] in ":-":
                return _sentence(rest.lstrip(":- "))
            said = _sentence(rest)
            return "This field " + said[:1].lower() + said[1:]
        return _sentence(text)
    return ""


def _condition_values(report: dict[str, Any]) -> dict[str, str]:
    """Condition name -> its value, when that is one literal."""
    out = {}
    for c in report.get("condition_names", []):
        values = c.get("values") or []
        if len(values) == 1:
            found = _QUOTED.fullmatch(str(values[0]).strip())
            if found:
                out[str(c["name"]).upper()] = _unquote(found)
    return out


def _message(
    rule: dict[str, Any], by_id: dict[str, dict[str, Any]], names: dict[str, str]
) -> str:
    """The first message the rule's branches (or the rules nested in them,
    down to :data:`MESSAGE_DEPTH`) show."""
    todo, seen = [(rule, 0)], set()
    while todo:
        current, depth = todo.pop(0)
        for branch in current.get("branches", []):
            for action in branch.get("actions", []):
                text = _literal_message(str(action.get("text", "")), names)
                if text:
                    return text
                nested = action.get("rule_id")
                if nested and nested not in seen and depth < MESSAGE_DEPTH:
                    seen.add(nested)
                    if nested in by_id:
                        todo.append((by_id[nested], depth + 1))
    return ""


def _where(rule: dict[str, Any], path: str) -> tuple[int | None, str]:
    """The rule's line in the program, and the copybook it sits in ("" when
    in the program itself)."""
    origin = rule.get("origin") or {}
    file = str(origin.get("file") or "").replace("\\", "/")
    line = origin.get("line") or (rule.get("location") or {}).get("line")
    if file and file != path and not file.endswith("/" + path):
        return line, Path(file).stem.upper()
    return line, ""


def plain_rules(report: dict[str, Any], path: str) -> dict[str, Any]:
    """The program's rules for the map: ``rules`` as ``[text, kind, line,
    from ("message" or "code"), paragraph, copybook]`` (validations, then
    calculations, by line, the same sentence once) and ``counts`` per
    kind (of the rules outside dead code; validations and calculations as
    listed, so a sentence two rules share counts once)."""
    by_id = {str(r["rule_id"]): r for r in report.get("rules", [])}
    names = _condition_values(report)
    rows: list[list[Any]] = []
    seen: set[str] = set()
    for kind in ("validation", "calculation"):
        for rule in report.get("rules", []):
            if rule.get("kind") != kind or rule.get("in_dead_code"):
                continue
            text = _message(rule, by_id, names) if kind == "validation" else ""
            source = "message" if text else "code"
            if not text:
                written = rule.get("formula") or rule.get("condition") or ""
                text = ("Checks " if kind == "validation" else "Calculates ") + str(
                    written
                )
            if text in seen:
                continue
            seen.add(text)
            line, book = _where(rule, path)
            rows.append([text, kind, line, source, rule.get("procedure") or "", book])
    live = [r for r in report.get("rules", []) if not r.get("in_dead_code")]
    return {
        "rules": rows,
        "counts": {
            "validation": sum(1 for r in rows if r[1] == "validation"),
            "calculation": sum(1 for r in rows if r[1] == "calculation"),
            "decision": sum(1 for r in live if r.get("kind") == "decision"),
        },
    }


def complexity_summary(report: dict[str, Any]) -> dict[str, Any]:
    """The highest and total cyclomatic complexity, how many paragraphs,
    and the paragraph with the highest."""
    procedures = report.get("procedures", [])
    worst = max(
        procedures, key=lambda p: p.get("cyclomatic_complexity", 0), default=None
    )
    summary = report.get("summary", {})
    return {
        "max": summary.get("max_complexity", 0),
        "total": summary.get("total_complexity", 0),
        "procedures": summary.get("procedure_count", len(procedures)),
        "worst": worst.get("name", "") if worst else "",
    }


def program_rules(result: Any, rel: str, ctx: Any = None) -> dict[str, Any]:
    """The rules, counts and complexity of the program a parse *result*
    holds (file *rel*): ``{"rules": [...], "counts": {...}, "complexity":
    {...}}``, or ``{}`` when it has no AST or an analyzer fails (logged at
    debug: one program never stops the scan). *ctx* is the program's
    ``ProgramContext``, when the caller has one."""
    ast = getattr(result, "ast", None)
    if ast is None:
        return {}
    try:
        report = cobol_api.stamp_report_origins(
            cobol_api.BusinessRuleExtractor()
            .analyze(ctx if ctx is not None else ast)
            .to_dict(),
            getattr(result, "expansion_source_map", None),
        )
        # the program's ProgramContext, when the caller has one: its flow
        # graph is lint's too
        complexity = (
            cobol_api.ComplexityAnalyzer()
            .analyze(ctx if ctx is not None else ast)
            .to_dict()
        )
        # wording too: a report of an unexpected shape costs only the rules,
        # never the program's connections
        return {
            **plain_rules(report, rel),
            "complexity": complexity_summary(complexity),
        }
    except Exception:
        logger.debug("rules and complexity failed for %s", rel, exc_info=True)
        return {}
