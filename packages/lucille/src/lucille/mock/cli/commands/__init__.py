"""One module per `lucille mock` subcommand (or tight family of them).

Each exposes its `_cmd_*` handler(s) and, next to each, the
`register_<name>(subparsers)` that adds its subparser and flags;
`lucille.mock.cli.parser.build_parser()` calls them in help order. Modules
here import from `lucille.mock.cli._common`, `lucille.mock.cli._args` and each
other, never from `lucille.mock.cli.main` or `lucille.mock.cli.parser` at import
time (`init`'s call-time import of `build_parser` and `job`'s of `main`
are the exceptions, documented there).
"""
