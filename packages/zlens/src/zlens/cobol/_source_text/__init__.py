"""Source text before tokens: fixed-format normalization, source-format
detection, compiler-directive stripping, conditional compilation and the
preprocessing exception hierarchy.

A leaf of the layer stack (it imports only ``_lines`` and
``_source_directive``), so the lexer can normalize fixed-format source and
read the indicator sets without importing :mod:`zlens.cobol.preprocess`,
which sits above it. :mod:`zlens.cobol.preprocess` re-exports the public
names, and ``zlens.cobol.preprocess._normalize`` /
``zlens.cobol.preprocess.source_format`` remain aliases of these modules.
"""
