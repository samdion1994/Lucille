"""The lucille MCP server, for AI agents: the only package that imports the
MCP SDK (the ``[mcp]`` extra).

:mod:`.cobol` serves the COBOL and JCL questions of
:class:`~lucille.workspace.agent.tools.CobolTools`; :mod:`.mock` serves the
lucille.mock runners of :class:`~lucille.mock.agent.MockyTools` and, on the
same server, the COBOL tools. The tools themselves live with their language
and import no SDK, so the CLI can answer the same questions without the
extra. An absolute ``import mcp`` still resolves to the SDK: only a
top-level package named ``mcp`` would shadow it.
"""
