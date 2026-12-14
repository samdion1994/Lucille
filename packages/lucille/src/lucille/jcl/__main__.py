"""Allow running lucille.jcl as ``python -m lucille.jcl``."""

from lucille.core import closed_stdout, interrupt

from .cli import main

raise SystemExit(interrupt.guard(lambda: closed_stdout.guard(main), "lu jcl"))
