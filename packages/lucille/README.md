# lucille

lucille reads IBM mainframe code (COBOL, JCL, PL/I and assembler) and tells you
what it does. It can also run COBOL unit tests with the files, SQL and calls
replaced by test data. Python 3.11 or later; no runtime dependencies
(`lucille[mcp]` adds the MCP server).

- **Install and quick start:** the [repository README](../../README.md).
- **Examples of every command**, per language: [docs/](docs/README.md).
- **Design notes**, audits and guides: [design/](design/).
- **Code, per language:** [COBOL](src/lucille/cobol/README.md), [JCL](src/lucille/jcl/README.md), [PL/I](src/lucille/pl1/README.md), [HLASM](src/lucille/asm/README.md), [COBOL tests](src/lucille/mock/README.md).
- **Contributing:** [CLAUDE.md](../../CLAUDE.md).

Licensed under the GNU AGPL v3.0 or later.
