"""Allow running zlens.jcl as ``python -m zlens.jcl``."""

from zlens.core import closed_stdout

from .cli import main

raise SystemExit(closed_stdout.guard(main))
