# lucille

lucille reads IBM mainframe code (COBOL, JCL, PL/I and assembler) and tells you
what it does. It can also run COBOL unit tests with the files, SQL and calls
replaced by test data. Python 3.11 or later; no runtime dependencies
(`lucille[mcp]` adds the MCP server).

- **Install and quick start:** the [repository README](https://github.com/samdion1994/Lucille#readme).
- **Examples of every command**, per language: [docs/](https://github.com/samdion1994/Lucille/blob/main/packages/lucille/docs/README.md).
- **Design notes**, audits and guides: [design/](https://github.com/samdion1994/Lucille/tree/main/packages/lucille/design).
- **Code, per language:** [COBOL](https://github.com/samdion1994/Lucille/blob/main/packages/lucille/src/lucille/cobol/README.md), [JCL](https://github.com/samdion1994/Lucille/blob/main/packages/lucille/src/lucille/jcl/README.md), [PL/I](https://github.com/samdion1994/Lucille/blob/main/packages/lucille/src/lucille/pl1/README.md), [HLASM](https://github.com/samdion1994/Lucille/blob/main/packages/lucille/src/lucille/asm/README.md), [COBOL tests](https://github.com/samdion1994/Lucille/blob/main/packages/lucille/src/lucille/mock/README.md).
- **Contributing:** [CONTRIBUTING.md](https://github.com/samdion1994/Lucille/blob/main/CONTRIBUTING.md) and [CLAUDE.md](https://github.com/samdion1994/Lucille/blob/main/CLAUDE.md).

## License

Licensed under the [GNU AGPL v3.0 or later](https://github.com/samdion1994/Lucille/blob/main/LICENSE).
Running `lu` on your own COBOL, JCL, PL/I or Assembler code does not relicense your source code.
For organizations that require a commercial license (for example, to embed Lucille in proprietary or hosted products without AGPL obligations), commercial licensing is available—please contact `@samdion1994` on GitHub.
