"""``python -m lucille.mcp``: the same as ``lu mcp``."""

import sys

from .api import main

sys.exit(main(prog="python -m lucille.mcp", prepare_process=True))
