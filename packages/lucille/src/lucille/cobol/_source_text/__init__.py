"""Source text before tokens: fixed-format normalization, source-format
detection, compiler-directive stripping, conditional compilation and the
preprocessing exception hierarchy.

A leaf of the layer stack (it imports only ``_lines`` and
``_source_directive``), so the lexer can normalize fixed-format source and
read the indicator sets without importing :mod:`lucille.cobol.preprocess`,
which sits above it. :mod:`lucille.cobol.preprocess` re-exports the public
names, and ``lucille.cobol.preprocess._normalize`` /
``lucille.cobol.preprocess.source_format`` remain aliases of these modules.
"""
