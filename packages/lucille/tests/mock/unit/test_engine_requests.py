"""The engine requests carry the subcommands' own options and defaults.

`lu mock init` and a job step build `GenerateSuiteRequest` and
`RunSuiteRequest` directly rather than parsing a command line, so a flag
added to `generate` or `run` must reach the request with the same
default, or those callers silently run with a different one."""

from __future__ import annotations

import argparse
import dataclasses

import pytest

from lucille.mock.cli.parser import build_parser
from lucille.mock.engine.generate_suite import GenerateSuiteRequest
from lucille.mock.engine.run_suite import RunSuiteRequest

#: Parser destinations `main` consumes before the command runs.
_CONSUMED_BY_MAIN = {"config", "no_config", "func", "command"}


def _subparser(name: str) -> argparse.ArgumentParser:
    parser = build_parser()
    action = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    return action.choices[name]


def _defaults(name: str) -> dict[str, object]:
    sub = _subparser(name)
    found: dict[str, object] = {}
    for action in sub._actions:
        if action.dest in ("help", *_CONSUMED_BY_MAIN):
            continue
        # --format and --json share `format`; the first is the real default.
        found.setdefault(action.dest, action.default)
    return found


def _field_default(cls: type, name: str) -> object:
    field = {f.name: f for f in dataclasses.fields(cls)}[name]
    if field.default_factory is not dataclasses.MISSING:
        return field.default_factory()
    return field.default


@pytest.mark.parametrize(
    ("command", "request_type", "required"),
    [
        ("generate", GenerateSuiteRequest, {"program"}),
        ("run", RunSuiteRequest, set()),
    ],
)
def test_every_flag_is_a_request_field_with_its_default(
    command: str, request_type: type, required: set[str]
) -> None:
    fields = {f.name for f in dataclasses.fields(request_type)}
    for dest, default in _defaults(command).items():
        assert dest in fields, f"`{command}` flag {dest!r} has no request field"
        if dest in required:
            continue
        assert _field_default(request_type, dest) == default, dest


@pytest.mark.parametrize("request_type", [GenerateSuiteRequest, RunSuiteRequest])
def test_from_namespace_copies_what_the_namespace_has(request_type: type) -> None:
    namespace = argparse.Namespace(program="P.cbl", copybook_path=["cpy"])
    request = request_type.from_namespace(namespace)
    assert request.program == "P.cbl"
    assert request.copybook_path == ["cpy"]
