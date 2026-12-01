"""JCL lint package.

See :mod:`lucille.jcl.lint.base` for the :class:`LintRule` interface,
:mod:`lucille.jcl.lint.rules` for the built-in rules, and
:mod:`lucille.jcl.lint.runner` for :func:`lint_job` and the SARIF renderer,
:mod:`lucille.jcl.lint.config` for TOML configuration and
:mod:`lucille.jcl.lint.suppress` for ``//* jcl-lint: disable=`` comments.
"""

from .base import LintRule
from .config import (
    LintConfig,
    LintConfigError,
    find_lint_config,
    lint_config_from_mapping,
    load_lint_config,
)
from .rules import BUILTIN_RULES
from .runner import (
    INVALID_JCL_CODE,
    PARSE_ERROR_CODE,
    all_rules,
    known_codes,
    lint_job,
    register_rule,
    to_sarif,
    to_sarif_files,
    unregister_rule,
)
from .suppress import Suppressions, parse_suppressions

__all__ = [
    "BUILTIN_RULES",
    "INVALID_JCL_CODE",
    "PARSE_ERROR_CODE",
    "LintConfig",
    "LintConfigError",
    "LintRule",
    "Suppressions",
    "all_rules",
    "find_lint_config",
    "known_codes",
    "lint_config_from_mapping",
    "lint_job",
    "load_lint_config",
    "parse_suppressions",
    "register_rule",
    "to_sarif",
    "to_sarif_files",
    "unregister_rule",
]
