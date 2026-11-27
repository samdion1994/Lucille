"""Allow running lucille.jcl as ``python -m lucille.jcl``."""

from lucille.core import closed_stdout

from .cli import main

raise SystemExit(closed_stdout.guard(main))
