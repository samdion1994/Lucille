"""`python -m lucille.mock`: the same CLI as the `lu mock` script."""

import sys

from lucille.core import closed_stdout, interrupt
from lucille.mock.cli.main import main

if __name__ == "__main__":
    sys.exit(interrupt.guard(lambda: closed_stdout.guard(main), "lu mock"))
