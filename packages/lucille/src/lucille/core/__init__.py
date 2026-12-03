"""Code the languages share, and nothing else.

A module enters :mod:`lucille.core` only when at least two languages use the
same code today, it holds no knowledge of any language (no column rules, no
suffixes, no dialects) and it adds no dependency. It imports no language and
no controller (``.importlinter``).

- :mod:`.config`: ``lucille.toml`` discovery and reading, ``resolve()``
- :mod:`.wrappers`: the site wrapper programs ``lucille.toml`` declares
- :mod:`.lines`: record splitting on ``\\n`` / ``\\r\\n`` / ``\\r``
- :mod:`.location`, :mod:`.recovery`: ``SourceLocation``, ``ErrorRecoveryMode``
- :mod:`.ast`: ``ASTNode``, the syntax-tree node base of cobol, pl1 and asm
- :mod:`.severity`, :mod:`.exit_codes`: ``Severity``, the exit-code contract
- :mod:`.paths`: ``is_within_directory``
- :mod:`.discovery`: ``iter_sources``
- :mod:`.isolated`: ``iter_isolated`` / ``map_isolated``, the worker pool
  where a dead worker costs one item, and the per-file limits
- :mod:`.state`: the per-user state layout, cache eviction, ``lu cache``
- :mod:`.profiling`: ``ProfilerContext``
- :mod:`.output`: ``Format``, ``emit``; :mod:`.output.sarif`: SARIF 2.1.0 logs
- :mod:`.closed_stdout`: a closed stdout (``| head``) exits 141 quietly
- :mod:`.cli_flags`: the shared command-line flags
"""

from lucille import __version__

__all__ = ["__version__"]
