"""Configuration for the lint runner.

Besides the :class:`LintConfig` dataclass, this module reads a lint
configuration from TOML: the ``[jcl.lint]`` table of the project's
``lucille.toml`` (or ``[tool.lucille.jcl.lint]`` in a ``pyproject.toml``; found
with :func:`find_lint_config`), or the top level of any other ``.toml``
file::

    [jcl.lint]
    select = ["JCL-LINT-001", "JCL-LINT-007"]   # default: every rule
    ignore = ["JCL-LINT-002"]
    critical-datasets = ["PROD.", ".MASTER."]
    system-hlqs = ["SYS1", "DSN*"]               # default: DEFAULT_SYSTEM_HLQS
    fail-on = "warning"              # error | warning (default) | info | never

    [jcl.lint.severity]
    "JCL-LINT-004" = "warning"
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.config import CONFIG_FILE, ConfigError, read_config
from lucille.core.exit_codes import NEVER
from lucille.core.severity import Severity

#: How severe each :class:`Severity` is, for :attr:`LintConfig.fail_on`
#: (:attr:`Severity.rank`).
SEVERITY_RANK: dict[Severity, int] = {severity: severity.rank for severity in Severity}


#: High-level qualifiers of z/OS and IBM product libraries, which JCL names
#: literally everywhere (``SYS1.MACLIB``, ``CEE.SCEERUN``, ``IGY.V6R4M0.SIGYCOMP``,
#: ``DSN.V13R1.SDSNLOAD``), so JCL-LINT-001 does not ask for a symbolic HLQ
#: on them.  A trailing ``*`` matches any qualifier starting with the rest.
DEFAULT_SYSTEM_HLQS: tuple[str, ...] = (
    "SYS1",
    "CEE",
    "CBC",
    "IGY*",
    "DSN*",
    "DFH*",
    "CICSTS*",
    "CSQ*",
    "IMS*",
    "ISP",
    "ISF",
    "GIM",
    "ASM",
    "HLA",
    "EQA*",
    "TCPIP",
    "CSF",
)


@dataclass
class LintConfig:
    """User-facing lint configuration.

    Attributes:
        enabled: Set of rule codes to run.  Empty set means "run every
            registered rule" (the default).
        disabled: Set of rule codes to skip.  Takes precedence over
            :attr:`enabled`.
        severities: Per-rule severity override map, e.g.
            ``{"JCL-LINT-002": Severity.INFO}``.
        critical_dataset_patterns: Dataset-name fragments (uppercased
            substring match) that mark a dataset as *critical* for rule
            JCL-LINT-003.  Example: ``["PROD.", ".MASTER."]``.
        fail_on: The lowest severity that makes the CLI exit 1, or
            ``"never"``. :func:`~lucille.jcl.lint.runner.lint_job` itself
            ignores it.
        system_hlqs: High-level qualifiers of system / product libraries
            that JCL-LINT-001 leaves alone (``*`` at the end matches a
            prefix).  Default :data:`DEFAULT_SYSTEM_HLQS`.
    """

    enabled: set[str] = field(default_factory=set)
    disabled: set[str] = field(default_factory=set)
    severities: dict[str, Severity] = field(default_factory=dict)
    critical_dataset_patterns: list[str] = field(default_factory=list)
    fail_on: Severity | str = Severity.WARNING
    system_hlqs: list[str] = field(default_factory=lambda: list(DEFAULT_SYSTEM_HLQS))

    def is_system_hlq(self, qualifier: str) -> bool:
        """True if *qualifier* (a dataset name's first) names system libraries."""
        qualifier = qualifier.upper()
        for entry in self.system_hlqs:
            entry = entry.upper()
            if entry.endswith("*"):
                if qualifier.startswith(entry[:-1]):
                    return True
            elif qualifier == entry:
                return True
        return False

    def should_run(self, code: str) -> bool:
        if code in self.disabled:
            return False
        if not self.enabled:
            return True
        return code in self.enabled

    def unknown_codes(self, known: Iterable[str]) -> list[str]:
        """The codes in :attr:`enabled`, :attr:`disabled` and the keys of
        :attr:`severities` that are not in *known*, sorted."""
        named = self.enabled | self.disabled | set(self.severities)
        return sorted(named - {code.upper() for code in known})

    def check_codes(self, known: Iterable[str]) -> None:
        """Raise :class:`LintConfigError` naming every rule code this
        configuration selects, ignores or re-grades that is not in *known*:
        a typo would otherwise turn a rule (or, in ``select``, every rule)
        off without a word."""
        unknown = self.unknown_codes(known)
        if unknown:
            raise LintConfigError(f"unknown rule code(s): {', '.join(unknown)}")

    def fails(self, severity: Severity) -> bool:
        """True if a finding of *severity* reaches :attr:`fail_on`."""
        if isinstance(self.fail_on, str) and self.fail_on.lower() == NEVER:
            return False
        return severity.at_least(Severity.parse(self.fail_on))


class LintConfigError(ValueError):
    """A lint configuration file or table that cannot be used."""


def parse_severity(value: object, where: str) -> Severity:
    """The :class:`Severity` named *value* (``"info"``, ``"warning"``,
    ``"error"``, any case); *where* names the setting in the error."""
    try:
        return Severity.parse(value, where)
    except ValueError as exc:
        raise LintConfigError(str(exc)) from None


def _codes(value: object, where: str) -> set[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise LintConfigError(f"{where}: expected a list of rule codes")
    return {v.upper() for v in value}


def lint_config_from_mapping(data: Mapping[str, Any]) -> LintConfig:
    """A :class:`LintConfig` from the keys of a ``[jcl.lint]``
    table; an unknown key raises :class:`LintConfigError`."""
    known = {
        "select",
        "ignore",
        "severity",
        "critical-datasets",
        "fail-on",
        "system-hlqs",
    }
    unknown = sorted(set(data) - known)
    if unknown:
        raise LintConfigError(f"unknown lint setting(s): {', '.join(unknown)}")
    config = LintConfig()
    if "select" in data:
        config.enabled = _codes(data["select"], "select")
    if "ignore" in data:
        config.disabled = _codes(data["ignore"], "ignore")
    severity = data.get("severity", {})
    if not isinstance(severity, Mapping):
        raise LintConfigError("severity: expected a table of code = severity")
    config.severities = {
        code.upper(): parse_severity(value, f"severity.{code}")
        for code, value in severity.items()
    }
    patterns = data.get("critical-datasets", [])
    if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
        raise LintConfigError("critical-datasets: expected a list of strings")
    config.critical_dataset_patterns = list(patterns)
    if "fail-on" in data:
        value = data["fail-on"]
        if isinstance(value, str) and value.strip().lower() == NEVER:
            config.fail_on = NEVER
        else:
            config.fail_on = parse_severity(value, "fail-on")
    if "system-hlqs" in data:
        hlqs = data["system-hlqs"]
        if not isinstance(hlqs, list) or not all(isinstance(h, str) for h in hlqs):
            raise LintConfigError("system-hlqs: expected a list of strings")
        config.system_hlqs = list(hlqs)
    return config


def _lint_table(path: Path) -> Mapping[str, Any] | None:
    """The ``[jcl.lint]`` table of a ``lucille.toml`` / ``pyproject.toml``."""
    try:
        return read_config(path).table("jcl", "lint")
    except ConfigError as exc:
        raise LintConfigError(str(exc)) from exc


def load_lint_config(path: str | Path) -> LintConfig:
    """Read the lint configuration in *path*.

    A ``lucille.toml`` contributes its ``[jcl.lint]`` table, a
    ``pyproject.toml`` its ``[tool.lucille.jcl.lint]`` (none means the
    defaults); any other file is the table itself.
    """
    path = Path(path)
    if path.name in (CONFIG_FILE, "pyproject.toml"):
        return lint_config_from_mapping(_lint_table(path) or {})
    try:
        return lint_config_from_mapping(read_config(path).data)
    except ConfigError as exc:
        raise LintConfigError(str(exc)) from exc


def find_lint_config(start: str | Path) -> Path | None:
    """The nearest ``lucille.toml`` (or ``pyproject.toml``) with a ``[jcl.lint]``
    table, looking in *start* (a file's directory when *start* is a file) and
    then each parent directory; ``None`` if there is none.

    Unlike :func:`lucille.core.config.find_config`, which stops at the nearest
    config of any kind, this passes over a config without the table and one
    that cannot be read, as ``lucille jcl lint`` always has.
    """
    here = Path(start).resolve()
    if not here.is_dir():
        here = here.parent
    for directory in (here, *here.parents):
        for name in (CONFIG_FILE, "pyproject.toml"):
            candidate = directory / name
            if not candidate.is_file():
                continue
            try:
                if _lint_table(candidate) is not None:
                    return candidate
            except LintConfigError:
                continue
    return None


__all__ = [
    "SEVERITY_RANK",
    "LintConfig",
    "LintConfigError",
    "find_lint_config",
    "lint_config_from_mapping",
    "load_lint_config",
    "parse_severity",
]
