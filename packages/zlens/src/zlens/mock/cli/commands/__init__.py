"""One module per `zlens mock` subcommand (or tight family of them).

Each exposes its `_cmd_*` handler(s) and, next to each, the
`register_<name>(subparsers)` that adds its subparser and flags;
`zlens.mock.cli.parser.build_parser()` calls them in help order. Modules
here import from `zlens.mock.cli._common`, `zlens.mock.cli._args` and each
other, never from `zlens.mock.cli.main` or `zlens.mock.cli.parser` at import
time (`init`'s call-time import of `build_parser` and `job`'s of `main`
are the exceptions, documented there).
"""
