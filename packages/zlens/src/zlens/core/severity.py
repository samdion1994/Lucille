"""How serious a finding is: ``error``, ``warning`` or ``info``.

The scale behind ``--min-severity`` filters and ``--fail-on`` gates. A
:class:`Severity` is a ``str``, so it compares equal to the plain names the
reports already carry.
"""

from __future__ import annotations

from enum import Enum, StrEnum

__all__ = ["SEVERITIES", "Severity"]


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:
        """0 for info, 1 for warning, 2 for error: higher is more severe."""
        return _RANK[self]

    def at_least(self, threshold: Severity | str) -> bool:
        """True when this is as severe as *threshold*, or more so."""
        return self.rank >= Severity.parse(threshold).rank

    @classmethod
    def parse(cls, value: object, where: str = "severity") -> Severity:
        """The severity named *value* (any case). *where* names the setting
        in the :class:`ValueError` raised for anything else."""
        # A str-valued Enum member (another StrEnum, or a ``(str, Enum)``)
        # is taken by its value; ``str()`` of a plain ``(str, Enum)`` member
        # would give ``Class.NAME`` instead.
        if isinstance(value, Enum) and isinstance(value.value, str):
            value = value.value
        if isinstance(value, str):
            try:
                return cls(value.lower())
            except ValueError:
                pass
        raise ValueError(
            f"{where}: expected 'info', 'warning' or 'error', got {value!r}"
        )


_RANK = {Severity.INFO: 0, Severity.WARNING: 1, Severity.ERROR: 2}

#: Every severity, most severe first.
SEVERITIES: tuple[Severity, ...] = (Severity.ERROR, Severity.WARNING, Severity.INFO)
