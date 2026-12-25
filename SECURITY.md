# Security Policy

## Scope

Lucille runs locally on your machine with no telemetry, external servers, or cloud services. Security-sensitive surfaces include:

- Parsing untrusted COBOL, JCL, PL/I, or HLASM inputs (e.g., denial of service, path traversal via copybook/include resolution)
- The `lu mock` GnuCOBOL compilation/execution harness and Docker toolchain setup (`lu mock setup`)
- Project-configured preprocessor modules (`[preprocess]` in `lucille.toml`), which execute user-supplied Python in the checkout
- The optional local HTTP server (`lu floorplan serve`) and MCP server (`lu mcp`)
- Generated HTML reports and interactive floorplan views (XSS from source identifiers or comments)

## Supported Versions

Security fixes are applied to the latest minor release on `main`.

| Version | Supported |
| ------- | --------- |
| `2.x`   | Yes       |
| `< 2.0` | No        |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately via GitHub Security Advisories:

https://github.com/samdion1994/Lucille/security/advisories/new

Please include:
- A description of the vulnerability and its potential impact
- Minimal reproduction steps (input file, CLI command, and Lucille version)
- Any suggested fix or mitigation, if you have one

You can expect an acknowledgment within 5 business days and coordinated disclosure once a fix is ready.
