"""The package version, in a leaf module.

Lower layers (the facts cache, ``CobolProgram.to_dict()`` metadata, SARIF
output, the CLI ``--version``) need the version string. Importing it from
the ``lucille.cobol`` facade would make each of them depend on the top of the
package; this module has no imports, so anything may read it. release-please
rewrites the line marked ``x-release-please-version``.
"""

from lucille import __version__  # one version for the whole package

__all__ = ["__version__"]
