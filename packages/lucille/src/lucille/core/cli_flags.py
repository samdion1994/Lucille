"""The command-line flags every language spells the same way.

Each builder adds one group of flags to an :class:`argparse.ArgumentParser`
and returns the main :class:`argparse.Action`, so a language can hang an old
spelling on it with :func:`add_deprecated_alias`. The language decides which
builders a command gets and passes in what only it knows (its output formats,
its search-path flag names); the spelling, the dest, the default and the help
text come from here.

Defaults follow the project decisions: ``--fail-on`` defaults to ``warning``,
``--error-recovery`` to ``collect-all``, ``--json`` is a permanent alias of
``--format json``, and a deprecated spelling keeps working for one release
with a warning; after it is removed, :func:`add_removed_alias` keeps the old
spelling as a hidden option that fails with the replacement's name.
"""

from __future__ import annotations

import argparse
import os
import sys
import warnings
from collections.abc import Sequence
from typing import Any

from lucille.core.exit_codes import FAIL_ON_CHOICES, USAGE
from lucille.core.recovery import ErrorRecoveryMode
from lucille.core.severity import SEVERITIES, Severity

__all__ = [
    "CONFIG_HELP",
    "add_config",
    "add_deprecated_alias",
    "add_removed_alias",
    "add_discovery",
    "add_error_recovery",
    "add_exclusive_option",
    "add_fail_on",
    "add_jobs",
    "add_output",
    "add_output_file",
    "add_profile",
    "add_rule_selection",
    "add_search_path",
    "add_verbosity",
    "comma_list",
    "extension_list",
    "usage_error",
    "warn_deprecated",
]

CONFIG_HELP = (
    "project configuration file (default: the nearest lucille.toml, or "
    "pyproject.toml with a [tool.lucille] table)"
)


def _int_at_least(minimum: int) -> Any:
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
        if value < minimum:
            raise argparse.ArgumentTypeError(f"must be at least {minimum}: {value}")
        return value

    parse.__name__ = "int"
    return parse


def git_revision(text: str) -> str:
    """A git revision flag's value (``--since``, ``--base``, ...). One that
    starts with ``-`` would reach git as an option (``--output=FILE`` makes
    ``git diff`` write a file), so it is refused (#25)."""
    if text.startswith("-"):
        raise argparse.ArgumentTypeError(
            f"not a git revision: {text!r} (it would be read as an option)"
        )
    return text


def is_option_like(revision: str) -> bool:
    """True for a revision git would read as an option (``-`` first)."""
    return revision.startswith("-")


def comma_list(text: str) -> list[str]:
    """``"A, B,,C"`` -> ``["A", "B", "C"]``: one value of a repeatable,
    comma-separated flag (``action="extend"`` joins the repeats)."""
    return [part.strip() for part in text.split(",") if part.strip()]


def extension_list(text: str) -> list[str]:
    """``"cbl,.CPY"`` -> ``[".cbl", ".cpy"]``."""
    return ["." + part.lower().lstrip(".") for part in comma_list(text)]


# --- exclusive groups --------------------------------------------------------
#
# Before Python 3.12.7 / 3.13.1 (so on 3.11, 3.12.0-3.12.6 and 3.13.0),
# argparse counts a flag in a mutually exclusive group as used only when its
# parsed value ``is not`` its default. So ``--json --format text`` passed when
# ``text`` was the default and both were the same interned literal (any
# in-process ``main([...])`` call); later releases check presence instead.
# The actions below hold every string default as a distinct ``str`` subclass
# instance, which no parsed value can be identical to. The wrapping happens in
# the ``default`` setter, so a later ``parser.set_defaults(dest=...)`` or a
# direct ``action.default = ...`` stays safe too.
#
# So ``parser.get_default(dest)`` and ``action.default`` return that subclass
# (equal to the plain string; only ``type(v) is str`` and ``is`` differ). The
# namespace still gets a plain ``str``: argparse runs the default of whichever
# action of a dest registered first through that action's ``type``, and every
# action here has one (``str`` unless given), so the order flags are added in
# does not matter.


class _ExclusiveDefault(str):
    """A string default no parsed value can be identical to.

    It compares, hashes, prints, formats and serializes exactly like the
    plain ``str``; only ``type(value) is str`` and ``is`` tell it apart.
    """


def _wrap_default(value: Any) -> Any:
    if (
        isinstance(value, str)
        and value is not argparse.SUPPRESS
        and not isinstance(value, _ExclusiveDefault)
    ):
        return _ExclusiveDefault(value)
    return value


class _ExclusiveDefaultMixin(argparse.Action):
    """Keeps :attr:`default` wrapped however it is set, and gives the action a
    ``type`` (``str`` unless one is given) so the default reaching the
    namespace is unwrapped, even for ``store_const``, which takes no
    ``type`` argument."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.type is None:
            self.type = str

    @property
    def default(self) -> Any:
        return self._exclusive_default

    @default.setter
    def default(self, value: Any) -> None:
        self._exclusive_default = _wrap_default(value)


class _ExclusiveStore(_ExclusiveDefaultMixin, argparse._StoreAction):
    pass


class _ExclusiveStoreConst(_ExclusiveDefaultMixin, argparse._StoreConstAction):
    pass


def add_exclusive_option(
    group: argparse._MutuallyExclusiveGroup, *flags: str, **kwargs: Any
) -> argparse.Action:
    """Add a valued flag (``action="store"``) to a mutually exclusive group
    so that giving it its default value still conflicts with the group's
    other members on Python 3.11.

    ``type`` defaults to ``str``: argparse runs a string default through
    ``type``, which hands the namespace a plain ``str``. ``parser.get_default``
    and ``action.default`` return the wrapped value, a ``str`` subclass (see
    :class:`_ExclusiveDefault`) equal to the plain one.
    """
    return group.add_argument(*flags, action=_ExclusiveStore, **kwargs)


def _recovery_mode(text: str) -> ErrorRecoveryMode:
    try:
        return ErrorRecoveryMode(text.strip().lower().replace("-", "_"))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid choice: {text!r} (choose from 'fail-fast', 'collect-all')"
        ) from None


def _severity(text: str) -> Severity:
    try:
        return Severity.parse(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _fail_on(text: str) -> str:
    value = text.strip().lower()
    if value not in FAIL_ON_CHOICES:
        choices = ", ".join(repr(c) for c in FAIL_ON_CHOICES)
        raise argparse.ArgumentTypeError(
            f"invalid choice: {text!r} (choose from {choices})"
        )
    return value


# --- deprecation -----------------------------------------------------------


def warn_deprecated(prog: str, old: str, new: str) -> None:
    """Tell the user *old* is going away: one line on stderr, and a
    :class:`DeprecationWarning` for callers and tests (``-W error`` turns it
    into an error)."""
    message = f"{old} is deprecated and will be removed in the next release; use {new}"
    print(f"{prog}: warning: {message}", file=sys.stderr)
    warnings.warn(message, DeprecationWarning, stacklevel=3)


class _DeprecatedAlias(argparse.Action):
    """An old spelling: warns, then does exactly what *target* does."""

    def __init__(
        self,
        option_strings: list[str],
        dest: str,
        target: argparse.Action,
        **kwargs: Any,
    ) -> None:
        super().__init__(option_strings, dest, **kwargs)
        self.target = target

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        warn_deprecated(parser.prog, option_string or "", self.target.option_strings[0])
        self.target(parser, namespace, values, option_string)


def add_deprecated_alias(
    parser: argparse.ArgumentParser | argparse._ArgumentGroup,
    old: str,
    target: argparse.Action,
) -> argparse.Action:
    """Accept *old* as a hidden spelling of *target* for one release.

    The alias takes the same values (type, choices, number of arguments) and
    stores into the same dest; using it prints a deprecation warning.
    """
    extra: dict[str, Any] = {}
    if target.type is not None:
        extra["type"] = target.type
    return parser.add_argument(
        old,
        action=_DeprecatedAlias,
        target=target,
        dest=target.dest,
        nargs=target.nargs,
        const=target.const,
        choices=target.choices,
        metavar=target.metavar,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
        **extra,
    )


class _RemovedAlias(argparse.Action):
    """A removed spelling: a usage error naming its replacement."""

    def __init__(
        self, option_strings: list[str], dest: str, replacement: str, **kwargs: Any
    ) -> None:
        super().__init__(option_strings, dest, **kwargs)
        self.replacement = replacement

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        parser.error(f"{option_string} was removed; use {self.replacement}")


def add_removed_alias(
    parser: argparse.ArgumentParser | argparse._ArgumentGroup,
    old: str,
    replacement: str,
    *,
    takes_value: bool = False,
) -> argparse.Action:
    """Keep *old*, a spelling removed after its deprecation, as a hidden option
    that exits with a usage error naming *replacement*.

    Without it, argparse's prefix matching would quietly read *old* as an
    abbreviation of a longer option (``--json`` for ``--json-report``).
    *takes_value* lets ``old VALUE`` reach the error instead of a confusing
    "unrecognized arguments: VALUE".
    """
    return parser.add_argument(
        old,
        action=_RemovedAlias,
        replacement=replacement,
        dest=argparse.SUPPRESS,
        nargs="?" if takes_value else 0,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )


def _aliases(
    parser: argparse.ArgumentParser, olds: Sequence[str], target: argparse.Action
) -> None:
    for old in olds:
        add_deprecated_alias(parser, old, target)


# --- builders --------------------------------------------------------------


class _OutputFile(argparse.Action):
    """``-o/--output FILE``; checks ``--no-clobber`` given before it."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        setattr(namespace, self.dest, values)
        _refuse_clobber(parser, namespace)


class _NoClobber(argparse.Action):
    """``--no-clobber``; checks ``-o/--output`` given before it."""

    def __init__(self, option_strings: Sequence[str], dest: str, **kwargs: Any):
        super().__init__(option_strings, dest, nargs=0, default=False, **kwargs)

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        setattr(namespace, self.dest, True)
        _refuse_clobber(parser, namespace)


def _refuse_clobber(
    parser: argparse.ArgumentParser, namespace: argparse.Namespace
) -> None:
    # Checked whichever of the two flags comes last, while the command line
    # is parsed: a refused run does no work and writes nothing. ``is True``:
    # a parser whose defaults were swapped for a sentinel (lucille cobol's
    # provided_dests) must not read the sentinel as the flag.
    output = getattr(namespace, "output", None)
    clobber_refused = getattr(namespace, "no_clobber", False) is True
    if clobber_refused and isinstance(output, str) and os.path.lexists(output):
        parser.error(f"{output} already exists (--no-clobber: not overwritten)")


def add_output_file(
    parser: argparse.ArgumentParser,
    flags: Sequence[str] = ("-o", "--output"),
    *,
    help: str = "write the output to FILE instead of stdout",
) -> argparse.Action:
    """``-o/--output FILE`` (``output``, default None) and ``--no-clobber``
    (``no_clobber``): with it, an existing FILE is a usage error (exit 2) and
    is left as it was (#53). Without it FILE is overwritten, as before."""
    action = parser.add_argument(
        *flags,
        dest="output",
        action=_OutputFile,
        metavar="FILE",
        default=None,
        help=help,
    )
    parser.add_argument(
        "--no-clobber",
        dest="no_clobber",
        action=_NoClobber,
        help="refuse to overwrite an existing --output FILE (exit 2)",
    )
    return action


def add_output(
    parser: argparse.ArgumentParser,
    formats: Sequence[str] = ("json", "text"),
    default: str = "json",
    *,
    output: bool = True,
    indent: bool = True,
) -> argparse.Action:
    """``--format``, ``--json`` (when json is a format), ``-o/--output FILE``
    with ``--no-clobber`` (:func:`add_output_file`) and ``--indent N``."""
    if default not in formats:
        raise ValueError(f"default format {default!r} is not one of {formats}")
    group = parser.add_mutually_exclusive_group()
    action = add_exclusive_option(
        group,
        "--format",
        choices=list(formats),
        default=default,
        help=f"output format (default: {default})",
    )
    if "json" in formats:
        group.add_argument(
            "--json",
            dest="format",
            action=_ExclusiveStoreConst,
            const="json",
            help="same as --format json",
        )
    if output:
        add_output_file(parser)
    if indent:
        parser.add_argument(
            "--indent",
            type=_int_at_least(0),
            default=2,
            metavar="N",
            help="JSON indentation; 0 prints one line (default: 2)",
        )
    return action


def add_fail_on(
    parser: argparse.ArgumentParser, default: str = "warning"
) -> argparse.Action:
    """``--fail-on {error,warning,info,never}``: the lowest finding severity
    that makes the command exit 1 (see :func:`lucille.core.exit_codes.exit_for`)."""
    return parser.add_argument(
        "--fail-on",
        type=_fail_on,
        default=_fail_on(default),
        metavar="{" + ",".join(FAIL_ON_CHOICES) + "}",
        help=f"exit 1 on a finding at or above this severity (default: {default})",
    )


def add_rule_selection(
    parser: argparse.ArgumentParser,
    *,
    min_severity: str | None = "info",
    ignore_aliases: Sequence[str] = (),
) -> argparse.Action:
    """``--select CODES``, ``--ignore CODES`` (comma-separated, repeatable)
    and ``--min-severity``. Returns the ``--ignore`` action."""
    parser.add_argument(
        "--select",
        type=comma_list,
        action="extend",
        default=None,
        metavar="CODES",
        help="run only these rules (comma-separated, repeatable)",
    )
    ignore = parser.add_argument(
        "--ignore",
        type=comma_list,
        action="extend",
        default=None,
        metavar="CODES",
        help="skip these rules (comma-separated, repeatable)",
    )
    _aliases(parser, ignore_aliases, ignore)
    parser.add_argument(
        "--min-severity",
        type=_severity,
        default=None if min_severity is None else Severity.parse(min_severity),
        metavar="{" + ",".join(reversed(SEVERITIES)) + "}",
        help=f"report findings at or above this severity (default: {min_severity})",
    )
    return ignore


def add_config(parser: argparse.ArgumentParser) -> argparse.Action:
    """``--config FILE`` and ``--no-config``, which cannot be combined."""
    group = parser.add_mutually_exclusive_group()
    action = group.add_argument(
        "--config", metavar="FILE", default=None, help=CONFIG_HELP
    )
    group.add_argument(
        "--no-config",
        action="store_true",
        help="ignore every configuration file",
    )
    return action


def add_search_path(
    parser: argparse.ArgumentParser,
    flag: str,
    *,
    what: str,
    dest: str | None = None,
) -> argparse.Action:
    """A repeatable search-path flag such as ``--copybook-path DIR``; *what*
    names what is searched for in the help text. The value is a list, empty
    when the flag is not given."""
    return parser.add_argument(
        flag,
        dest=dest,
        action="append",
        default=[],
        metavar="DIR",
        help=f"directory to search for {what} (repeatable)",
    )


def add_discovery(parser: argparse.ArgumentParser) -> argparse.Action:
    """``--glob`` and ``--exclude`` (repeatable) and ``--extensions``, which
    replaces the language's default suffixes. Returns the ``--glob`` action;
    feed the values to :func:`lucille.core.discovery.iter_sources`."""
    action = parser.add_argument(
        "--glob",
        action="append",
        default=[],
        metavar="PATTERN",
        help="also take files whose name matches PATTERN (repeatable)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help="skip files whose relative path or name matches PATTERN (repeatable)",
    )
    parser.add_argument(
        "--extensions",
        type=extension_list,
        default=None,
        metavar="EXTS",
        help="comma-separated suffixes to take instead of the defaults",
    )
    return action


def add_jobs(
    parser: argparse.ArgumentParser,
    default: int = 1,
    *,
    aliases: Sequence[str] = (),
) -> argparse.Action:
    """``-j/--jobs N``: how many files to work on at once."""
    action = parser.add_argument(
        "-j",
        "--jobs",
        type=_int_at_least(1),
        default=default,
        metavar="N",
        help=f"work on N files at once (default: {default})",
    )
    _aliases(parser, aliases, action)
    return action


def add_error_recovery(
    parser: argparse.ArgumentParser, default: str = "collect-all"
) -> argparse.Action:
    """``--error-recovery {fail-fast,collect-all}``; the value is an
    :class:`~lucille.core.recovery.ErrorRecoveryMode`."""
    return parser.add_argument(
        "--error-recovery",
        type=_recovery_mode,
        default=_recovery_mode(default),
        metavar="{fail-fast,collect-all}",
        help=(
            "stop at the first parse error, or record every error and keep "
            f"parsing (default: {default})"
        ),
    )


def add_profile(parser: argparse.ArgumentParser, top_n: int = 20) -> argparse.Action:
    """``--profile``, ``--profile-top-n N`` and ``--profile-output FILE``
    (for :class:`lucille.core.profiling.ProfilerContext`)."""
    action = parser.add_argument(
        "--profile",
        action="store_true",
        help="measure time and memory and include them in the output",
    )
    parser.add_argument(
        "--profile-top-n",
        type=_int_at_least(0),
        default=top_n,
        metavar="N",
        help=f"how many of the slowest functions to list (default: {top_n})",
    )
    parser.add_argument(
        "--profile-output",
        metavar="FILE",
        default=None,
        help="also write the cProfile data to FILE (.prof)",
    )
    return action


def add_verbosity(parser: argparse.ArgumentParser) -> argparse.Action:
    """``-q/--quiet`` and ``-v/--verbose``, which cannot be combined.
    Returns the ``--quiet`` action."""
    group = parser.add_mutually_exclusive_group()
    action = group.add_argument(
        "-q", "--quiet", action="store_true", help="print only errors"
    )
    group.add_argument("-v", "--verbose", action="store_true", help="print more detail")
    return action


def usage_error(prog: str, message: str) -> int:
    """Print ``<prog>: error: <message>`` to stderr and return the usage exit
    code (2): the one error format for every language, for errors found after
    argument parsing (a missing file, a bad combination)."""
    print(f"{prog}: error: {message}", file=sys.stderr)
    return USAGE
