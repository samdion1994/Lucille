"""Standalone entry point for the Nuitka-compiled ``lucille`` executable.

Lives outside the lucille package deliberately: Nuitka compiles whichever file
it is pointed at as the onefile's ``__main__``, which runs with no package
context, so a compiled entry point inside the package would break on any
relative import anywhere in its call graph. One binary carries every
language and ``lucille mock``; it takes the same arguments as the ``lucille``
console script. See ``scripts/build_executable.sh``.
"""

from lucille.cli import run

if __name__ == "__main__":
    run()
