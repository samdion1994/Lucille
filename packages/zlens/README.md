# zlens

zlens reads IBM mainframe code (COBOL, JCL, PL/I and assembler) and tells you
what it does. It can also run COBOL unit tests with the files, SQL and calls
replaced by test data. Python 3.11 or later; no runtime dependencies
(`zlens[mcp]` adds the MCP server).

- **Install and quick start:** the [repository README](../../README.md).
- **Examples of every command**, per language: [docs/](docs/README.md).
- **Design notes**, audits and guides: [design/](design/).
- **Code, per language:** [COBOL](src/zlens/cobol/README.md), [JCL](src/zlens/jcl/README.md), [PL/I](src/zlens/pl1/README.md), [HLASM](src/zlens/asm/README.md), [COBOL tests](src/zlens/mock/README.md).
- **Contributing:** [CLAUDE.md](../../CLAUDE.md).

Licensed under the GNU AGPL v3.0 or later.
