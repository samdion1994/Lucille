"""IMS ACBGEN control statements: what the ACB Maintenance utility builds and deletes.

The utility (``DFSUACB0``, the ``ACBGEN`` procedure) reads ``BUILD`` and
``DELETE`` statements from SYSIN::

     BUILD PSB=ALL
     BUILD PSB=(PSB1,PSB2)
     BUILD DBD=(CUSTDB),BLDPSB=NO
     DELETE PSB=(OLDPSB)

``parse_acb(source)`` reads them, with the assembler coding rules of the gen
macros (column 72 continuation onto column 16, ``*`` comments, a remark after
the operands). A statement that starts in column 1, as hand-typed SYSIN often
does, is read too; so is a whole ACBGEN job, whose ``//`` and ``/*`` records
are skipped. Which PSBs a ``BUILD DBD=`` rebuilds, and whether the members it
names exist, is :func:`lucille.defs.link_ims`'s.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from lucille.core.lines import blank_jcl_records

from ._asm import AsmStatement, flatten, keyword_texts, read_statements

_ACTIONS = ("BUILD", "DELETE")
#: A PSB or DBD member name: up to 8 characters, national characters allowed.
_NAME = re.compile(r"^[A-Z@#$][A-Z0-9@#$]{0,7}$")


@dataclass
class AcbStatement:
    """One BUILD or DELETE statement."""

    action: str
    line: int
    psbs: list[str] = field(default_factory=list)
    dbds: list[str] = field(default_factory=list)
    #: ``BUILD PSB=ALL``: every PSB in PSBLIB.
    all_psbs: bool = False
    #: ``BLDPSB=NO`` clears it: a ``BUILD DBD=`` does not rebuild the PSBs
    #: that reference the DBD.
    bldpsb: bool = True
    keywords: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "psbs": self.psbs,
            "dbds": self.dbds,
            "all_psbs": self.all_psbs,
            "bldpsb": self.bldpsb,
            "line": self.line,
            "keywords": self.keywords,
        }


@dataclass
class AcbDefinitions:
    statements: list[AcbStatement] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    #: Statements that are not BUILD or DELETE, by name.
    ignored_statements: dict[str, int] = field(default_factory=dict)

    def _names(self, action: str, attr: str) -> list[str]:
        out: list[str] = []
        for stmt in self.statements:
            if stmt.action == action:
                for name in getattr(stmt, attr):
                    if name not in out:
                        out.append(name)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "ACB",
            "statements": [s.to_dict() for s in self.statements],
            "build_all_psbs": any(
                s.all_psbs for s in self.statements if s.action == "BUILD"
            ),
            "build_psbs": self._names("BUILD", "psbs"),
            "build_dbds": self._names("BUILD", "dbds"),
            "delete_psbs": self._names("DELETE", "psbs"),
            "delete_dbds": self._names("DELETE", "dbds"),
            "ignored_statements": self.ignored_statements,
            "warnings": self.warnings,
        }


def _member_names(value: Any) -> list[str]:
    names: list[str] = []
    for item in flatten(value) if value is not None else []:
        clean = item.strip().upper()
        if clean and clean not in names:
            names.append(clean)
    return names


def _statement(stmt: AsmStatement) -> AcbStatement:
    psbs = _member_names(stmt.keyword("PSB"))
    all_psbs = "ALL" in psbs
    bldpsb = (stmt.text("BLDPSB") or "YES").strip().upper() not in ("NO", "N")
    return AcbStatement(
        action=stmt.operation,
        line=stmt.line,
        psbs=[] if all_psbs else psbs,
        dbds=_member_names(stmt.keyword("DBD")),
        all_psbs=all_psbs,
        bldpsb=bldpsb,
        keywords=keyword_texts(stmt),
    )


def parse_acb(source: str) -> AcbDefinitions:
    """The BUILD and DELETE statements of an ACBGEN SYSIN member (or job)."""
    result = AcbDefinitions()
    for stmt in read_statements(blank_jcl_records(source), name_field=False):
        if stmt.operation not in _ACTIONS:
            result.ignored_statements[stmt.operation] = (
                result.ignored_statements.get(stmt.operation, 0) + 1
            )
            continue
        acb = _statement(stmt)
        if (
            "PSB" not in stmt.keywords
            and "DBD" not in stmt.keywords
            and stmt.positional
        ):
            # Another utility's DELETE (IDCAMS ``DELETE ORD.DB CLUSTER``) in
            # the same job: not an ACBGEN statement.
            result.ignored_statements[stmt.operation] = (
                result.ignored_statements.get(stmt.operation, 0) + 1
            )
            continue
        if not acb.psbs and not acb.dbds and not acb.all_psbs:
            result.warnings.append(
                {"line": stmt.line, "message": f"{acb.action} without PSB= or DBD="}
            )
            continue
        if acb.all_psbs and len(_member_names(stmt.keyword("PSB"))) > 1:
            result.warnings.append(
                {
                    "line": stmt.line,
                    "message": f"{acb.action} PSB=ALL with other names: they are "
                    "ignored",
                }
            )
        odd = [n for n in acb.psbs + acb.dbds if not _NAME.match(n)]
        if odd:
            result.warnings.append(
                {
                    "line": stmt.line,
                    "message": f"{acb.action}: {', '.join(odd)} is not a member name "
                    "(an operand list continued without a column-72 mark?)",
                }
            )
        unknown = sorted(set(stmt.keywords) - {"PSB", "DBD", "BLDPSB"})
        if unknown:
            result.warnings.append(
                {
                    "line": stmt.line,
                    "message": f"{acb.action}: unknown operand(s) {', '.join(unknown)}",
                }
            )
        result.statements.append(acb)
    return result
