"""`python -m zlens.mock`: the same CLI as the `zlens mock` script."""

import sys

from zlens.core import closed_stdout
from zlens.mock.cli.main import main

if __name__ == "__main__":
    sys.exit(closed_stdout.guard(main))
