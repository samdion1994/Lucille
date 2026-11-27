"""``python -m zlens.mcp``: the same as ``zlens mcp``."""

import sys

from .api import main

sys.exit(main(prog="python -m zlens.mcp", prepare_process=True))
