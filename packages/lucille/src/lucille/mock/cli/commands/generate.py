"""`lu mock generate`: scaffold (or `--fill`) a .cut file for a program."""

from __future__ import annotations

import argparse
import dataclasses
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lucille.core import atomic_write
from lucille.core.exit_codes import FINDINGS, OK, USAGE
from lucille.core.lines import split_source_lines
from lucille.mock._lines import SourceEncodingError, read_utf8_source
from lucille.mock.cli._args import _suite_name, add_copybook_path, add_format
from lucille.mock.cli._common import (
    _apply_config_to_args,
    _check_input_files,
    _check_rows_non_negative,
    _default_output,
    _print_cics_eib_synthesis,
    _print_linkage_neutralization,
    _report_unsupported_boundaries,
    _warn_asserting_nothing,
    _write_report_file,
)
from lucille.mock.debugging_lines import activate_debugging_lines

logger = logging.getLogger(__name__)


def _reindent_snippet(snippet: str, indent_unit: str) -> str:
    """Re-render a `directive_snippet()` block (always emitted with a
    hardcoded 4-space unit: MOCK/END-MOCK at 4, body at 8) using
    `indent_unit` instead, preserving relative depth. Used by `--fill` so
    an inserted block matches the target file's own indentation rather
    than always assuming 4 spaces."""
    out_lines = []
    for line in snippet.splitlines():
        stripped = line.lstrip(" ")
        depth = (len(line) - len(stripped)) // 4
        out_lines.append(f"{indent_unit * depth}{stripped}")
    return "\n".join(out_lines)


def _detect_mock_indent(raw_lines: list[str]) -> str:
    """Return the indentation used by existing ``MOCK`` directives, else 4 spaces."""
    for raw in raw_lines:
        stripped = raw.lstrip(" ")
        if stripped.upper().startswith("MOCK "):
            return raw[: len(raw) - len(stripped)]
    return "    "


def _find_case_perform_line(
    raw_lines: list[str], case_line: int, end_line: int
) -> int | None:
    """The case's own PERFORM line: the first PERFORM in its range
    that is *not* inside a MOCK ... END-MOCK body (a mock body is
    verbatim COBOL and may itself PERFORM a paragraph; anchoring on
    that would splice the new block into the middle of another
    mock's body)."""
    from lucille.mock.dsl.parser import (
        _END_MOCK_RE,
        _MOCK_BARE_RE,
        _MOCK_QUOTED_RE,
        _PERFORM_RE,
    )

    in_mock_body = False
    for line_no in range(max(case_line, 1), min(end_line, len(raw_lines)) + 1):
        text = raw_lines[line_no - 1].strip()
        if in_mock_body:
            if _END_MOCK_RE.match(text):
                in_mock_body = False
            continue
        if _MOCK_QUOTED_RE.match(text) or _MOCK_BARE_RE.match(text):
            in_mock_body = True
            continue
        if _PERFORM_RE.match(text):
            return line_no
    return None


def _build_case_fill_blocks(
    fixable: list[Any],
    raw_lines: list[str],
    case_line: int,
    end_line: int,
    perform_line_no: int,
    indent: str,
) -> tuple[list[str], list[tuple[int, str, int]]]:
    """Build de-duplicated MOCK blocks to insert before *perform_line_no*."""
    # One block per distinct directive, not per site: two reachable
    # READs of the same file produce two UNMOCKED_READ reasons with
    # the same header, and the parser rejects a duplicate MOCK.
    seen_headers: set[str] = {
        _header_line(raw_lines[ln - 1])
        for ln in range(max(case_line, 1), min(end_line, len(raw_lines)) + 1)
    }
    new_lines: list[str] = []
    blocks: list[tuple[int, str, int]] = []
    for reason in fixable:
        assert reason.suggested_fix is not None  # `fixable` was filtered on this
        snippet = _reindent_snippet(reason.suggested_fix, indent)
        header = snippet.splitlines()[0].strip()
        if header in seen_headers:
            continue
        seen_headers.add(header)
        block_lines = snippet.splitlines()
        new_lines.extend(block_lines)
        blocks.append((perform_line_no, header, len(block_lines)))
    return new_lines, blocks


def _plan_cut_fill(
    suite: Any,
    checked: Any,
    raw_lines: list[str],
    indent: str,
) -> tuple[
    dict[int, list[str]],
    list[tuple[int, str, int]],
    list[tuple[str, list[str]]],
    list[str],
    int,
]:
    """Plan per-line insertions, inserted block metadata, unlocated cases, and warnings."""
    case_starts = sorted({case.line for case in suite.test_cases if case.line})
    per_line_inserts: dict[int, list[str]] = {}
    inserted_blocks: list[tuple[int, str, int]] = []
    # Cases whose PERFORM line could not be found, with the headers they
    # needed: a PROVIDER-expanded case's own range (its ROW line) holds
    # no PERFORM, but the block inserted for the shared template covers
    # every row -- so such a case is only a problem when nothing did.
    unlocated: list[tuple[str, list[str]]] = []
    warnings: list[str] = []
    filled_cases = 0

    for case_index, case in enumerate(suite.test_cases):
        reasons = checked.unmocked_reasons.get(case_index, [])
        fixable = [r for r in reasons if r.suggested_fix]
        for r in reasons:
            if not r.suggested_fix:
                warnings.append(f"TESTCASE {case.name!r}: {r.code}: {r.message}")
        if not fixable:
            continue
        later = [ln for ln in case_starts if case.line and ln > case.line]
        end_line = (min(later) - 1) if later else len(raw_lines)
        perform_line_no = (
            _find_case_perform_line(raw_lines, case.line, end_line)
            if case.line
            else None
        )
        if perform_line_no is None:
            unlocated.append(
                (
                    case.name,
                    [
                        _reindent_snippet(r.suggested_fix, indent)
                        .splitlines()[0]
                        .strip()
                        for r in fixable
                        if r.suggested_fix is not None
                    ],
                )
            )
            continue
        new_lines, blocks = _build_case_fill_blocks(
            fixable, raw_lines, case.line, end_line, perform_line_no, indent
        )
        if not new_lines:
            continue
        per_line_inserts.setdefault(perform_line_no, []).extend(new_lines)
        inserted_blocks.extend(blocks)
        filled_cases += 1

    return per_line_inserts, inserted_blocks, unlocated, warnings, filled_cases


def _apply_cut_inserts(
    cut_path: Path,
    original_text: str,
    raw_lines: list[str],
    newline: str,
    per_line_inserts: dict[int, list[str]],
    inserted_blocks: list[tuple[int, str, int]],
) -> list[tuple[int, str]]:
    """Write *per_line_inserts* into *cut_path* and return ``(final_line, header)``."""
    result_lines: list[str] = []
    # Report each inserted block at the line it lands on in the
    # written file, not the pre-insertion line it was anchored to.
    final_line_of: dict[int, int] = {}
    for line_no, raw in enumerate(raw_lines, start=1):
        if line_no in per_line_inserts:
            final_line_of[line_no] = len(result_lines) + 1
            result_lines.extend(per_line_inserts[line_no])
        result_lines.append(raw)
    new_text = newline.join(result_lines)
    if original_text.endswith(("\n", "\r\n")):
        new_text += newline
    atomic_write.write_text(cut_path, new_text, newline="")
    inserted_headers: list[tuple[int, str]] = []
    offset_within_anchor: dict[int, int] = {}
    for anchor, header, block_len in inserted_blocks:
        start = final_line_of[anchor] + offset_within_anchor.get(anchor, 0)
        inserted_headers.append((start, header))
        offset_within_anchor[anchor] = offset_within_anchor.get(anchor, 0) + block_len
    return inserted_headers


def _report_fill_outcome(
    cut_path: Path,
    args: argparse.Namespace,
    checked: Any,
    inserted_headers: list[tuple[int, str]],
    warnings: list[str],
    filled_cases: int,
    added_blocks: int,
) -> int:
    """Print fill summary, warnings, and any unfixable problems; return exit code."""
    print(
        f"lu mock generate --fill: added {added_blocks} mock block(s) "
        f"across {filled_cases} test case(s)"
    )
    _json_fields(
        args, cutFile=str(cut_path), filledCases=filled_cases, addedBlocks=added_blocks
    )
    for line_no, header in inserted_headers:
        print(f"{cut_path}:{line_no}: {header}")
    for warning in warnings:
        print(f"lu mock generate: {warning}")

    # Everything `lint` would still refuse that no MOCK block can fix
    # (a flow-mock target that doesn't exist, a terminator layout, an
    # UNMOCKED_* reason with no mechanical fix): print it and fail, so
    # `--fill` exiting 0 means the next `lint` exits 0 too.
    # Only the per-TESTCASE UNMOCKED_* lines `--fill` read from
    # `unmocked_reasons` count as handled: a hook PERFORM's refusal reads
    # the same way ("refused (UNMOCKED_...)") but nothing here inserts
    # into BEFORE-EACH/BEFORE-ALL, so matching on the prefix exited 0 with
    # nothing filled and the next lint failed again (issue #208).
    filled = {
        f"refused ({r.code}): {r.message}"
        for reasons in checked.unmocked_reasons.values()
        for r in reasons
        if r.code.startswith("UNMOCKED_")
    }
    remaining = [
        problem
        for problem in checked.problems
        if not problem.startswith("  ") and problem not in filled
    ]
    for problem in remaining:
        print(f"lu mock generate: {problem}")
    return FINDINGS if (remaining or warnings) else OK


def _fill_cut_file(source_path: Path, cut_path: Path, args: argparse.Namespace) -> int:
    """`lu mock generate --fill CUT_FILE`: insert only the missing MOCK
    blocks CUT_FILE's own test cases need (from the same UNMOCKED_*
    analysis `lint` runs), writing back to CUT_FILE in place. Every
    existing directive, EXPECT, VERIFY, and comment is preserved
    byte-for-byte -- this is a text insertion at known line numbers, not
    a re-serialization of the parsed model (which would risk
    reformatting hand-written directives). An existing MOCK block is
    never edited even if its body is empty or wrong -- filling in a gap
    is safe to automate, rewriting authored logic is not.

    Reuses `checks.run_static_checks`'s own `check_test_case` pass (via
    its `unmocked_reasons`) rather than re-running reachability analysis
    independently, so `--fill` and `lint` can never disagree about what's
    missing."""
    from lucille.mock.engine.checks import run_static_checks

    if not _check_input_files("lu mock generate", cut_path):
        return FINDINGS

    checked = run_static_checks(source_path, cut_path, args.copybook_path)
    if checked.suite is None:
        for problem in checked.problems:
            print(
                problem if problem.startswith("  ") else f"lu mock generate: {problem}"
            )
        return FINDINGS

    # Untranslated newlines: read_text() turns CRLF into LF, which made the
    # CRLF check below dead and rewrote a CRLF .cut as LF on POSIX; the
    # write below uses newline="" so Windows does not turn "\r\n" into
    # "\r\r\n" (or an LF file into CRLF) either.
    original_text = read_utf8_source(cut_path, keep_newlines=True)
    newline = "\r\n" if "\r\n" in original_text else "\n"
    raw_lines = original_text.splitlines()
    indent = _detect_mock_indent(raw_lines)

    per_line_inserts, inserted_blocks, unlocated, warnings, filled_cases = (
        _plan_cut_fill(checked.suite, checked, raw_lines, indent)
    )
    inserted_headers = (
        _apply_cut_inserts(
            cut_path,
            original_text,
            raw_lines,
            newline,
            per_line_inserts,
            inserted_blocks,
        )
        if per_line_inserts
        else []
    )
    covered = {header for _, header, _ in inserted_blocks}
    for case_name, headers in unlocated:
        if not all(header in covered for header in headers):
            warnings.append(
                f"TESTCASE {case_name!r}: could not locate its PERFORM line "
                f"to insert a fix before -- skipped"
            )
    return _report_fill_outcome(
        cut_path,
        args,
        checked,
        inserted_headers,
        warnings,
        filled_cases,
        len(inserted_blocks),
    )


def _json_fields(args: argparse.Namespace, **fields: Any) -> None:
    """Record fields for `generate --json`'s document (cli/json_output.py);
    a no-op without --json."""
    payload = getattr(args, "_json_payload", None)
    if payload is not None:
        payload.update(fields)


def _header_line(raw: str) -> str:
    """A `.cut` line normalized the way `--fill` compares MOCK headers:
    stripped, so an existing `MOCK READ INV-FILE` (any indentation) is
    recognized as already present."""
    return raw.strip()


def _refused(reasons: list[Any]) -> bool:
    """Print each refusal reason; True when there was any."""
    for reason in reasons:
        print(f"lu mock generate: refused ({reason.code}): {reason.message}")
    return bool(reasons)


def _generate_fill(args: argparse.Namespace, source_path: Path) -> int:
    """`generate --fill`: add the missing mocks to an existing .cut."""
    conflicting = [
        flag
        for flag, value in (
            ("-o/--output", args.output),
            ("--with-data", args.with_data),
            ("--fixtures", args.fixtures),
        )
        if value
    ]
    if conflicting:
        print(
            f"lu mock generate: --fill is not valid together with "
            f"{', '.join(conflicting)} -- --fill always writes back to "
            f"the file it read"
        )
        return FINDINGS
    _apply_config_to_args(args, source_path)
    return _fill_cut_file(source_path, Path(args.fill), args)


def _placeholder_pairs(args: argparse.Namespace) -> list[tuple[str, str]] | None:
    """The --placeholder CATEGORY:KEY pairs; None (reported) when one is
    malformed.

    Category is uppercased for comparison (a bundle fixture's own
    `category` string is always uppercase, e.g. "READ"/"SQL"); the key is
    left exactly as given -- the bundle carries it case-sensitively."""
    placeholder_pairs: list[tuple[str, str]] = []
    for value in args.placeholder:
        if ":" not in value:
            print(
                f"lu mock generate: --placeholder must be CATEGORY:KEY, got {value!r}",
                file=sys.stderr,
            )
            return None
        category, _, key = value.partition(":")
        placeholder_pairs.append((category.upper(), key))
    return placeholder_pairs


def _load_fixtures_bundle(args: argparse.Namespace) -> tuple[bool, Any]:
    """`--fixtures FILE`: (False, None) when it cannot be loaded."""
    from lucille.mock.dsl.fixture_bundle import (
        UnsupportedBundleVersionError,
        load_fixture_bundle_file,
    )

    fixtures_path = Path(args.fixtures)
    if not fixtures_path.is_file():
        print(f"lu mock generate: no such file: {fixtures_path}")
        return False, None
    try:
        return True, load_fixture_bundle_file(fixtures_path)
    except UnsupportedBundleVersionError as exc:
        print(f"lu mock generate: {exc}")
        return False, None
    except Exception as exc:  # malformed JSON, missing required keys, ...
        print(f"lu mock generate: invalid fixture bundle {fixtures_path}: {exc}")
        return False, None


def _generated_bundle(args: argparse.Namespace, source_path: Path) -> tuple[bool, Any]:
    """One case per scenario: the fixture bundle generated from the program.

    One case per scenario is the default (--with-data only makes it
    explicit). When it was NOT asked for explicitly, a generator failure
    degrades to the per-paragraph scaffold with a note instead of failing
    the command: an editor's "new test suite" button should still produce
    a suite on a program the generator can't handle. An explicit
    --with-data keeps the hard failure. Returns (False, None) for a hard
    failure, (True, None) to fall back to per-paragraph."""
    from lucille.cobol.api import CopybookNotFoundError
    from lucille.mock.dsl.call_arguments import fill_call_arguments
    from lucille.mock.dsl.entry_parameters import (
        add_entry_parameters,
        fixture_generator,
    )
    from lucille.mock.dsl.fixture_bundle import load_fixture_bundle
    from lucille.mock.project.discovery import copybook_not_found_hint

    try:
        # A subprogram's USING parameters are its interface (#275): the
        # scaffold sets them and stubs what the program hands back.
        generator = fixture_generator(args.rows)
        cp_bundle = generator.generate_with_scenarios_from_file(
            str(source_path),
            mode=args.scenarios,
            seed=args.seed,
            copybook_paths=args.copybook_path,
        )
        bundle_data = add_entry_parameters(
            cp_bundle.to_dict(bundle_version=1),
            str(source_path),
            args.copybook_path,
        )
        # A CALL argument the layout index cannot hold (a 05-level
        # group, one table element) gets its fields from the DATA
        # DIVISION instead of no value at all.
        bundle_data, filled_arguments = fill_call_arguments(
            bundle_data, str(source_path), args.copybook_path
        )
        for line in filled_arguments:
            print(f"lu mock generate: note: {line}", file=sys.stderr)
        return True, load_fixture_bundle(bundle_data)
    except Exception as exc:
        print(f"lu mock generate: fixture bundle generation failed: {exc}")
        # lu cobol wraps the not-found error in a ProgramLayoutError;
        # the actionable hint applies to the cause just the same.
        if isinstance(exc, CopybookNotFoundError) or isinstance(
            exc.__cause__, CopybookNotFoundError
        ):
            print(copybook_not_found_hint(exc))
            return False, None
        if args.with_data:
            return False, None
        print(
            "lu mock generate: falling back to one test case per "
            "paragraph (--per-paragraph)"
        )
        return True, None


def _warn_unmatched_placeholders(
    bundle: Any, placeholder_pairs: list[tuple[str, str]]
) -> None:
    # Fail-loud: a --placeholder pair that never matches a bundle
    # fixture is reported rather than a silent no-op (deliberately
    # improves on the parked feature/generate-with-data branch's own
    # behavior -- see this repo's own unify-with-data plan, Task 4).
    bundle_fixture_keys = {
        (fixture.category, fixture.key)
        for scenario in (bundle.scenarios if bundle is not None else [])
        for fixture in scenario.fixtures
    }
    for category, key in placeholder_pairs:
        if (category, key) not in bundle_fixture_keys:
            print(
                f"lu mock generate: warning: --placeholder "
                f"{category}:{key} matched no fixture",
                file=sys.stderr,
            )


def _expand_and_parse(
    args: argparse.Namespace, source_path: Path
) -> tuple[Any, str, str, dict[int, tuple[str, int]]] | None:
    """Expand the copybooks and parse the program: (parse result, expanded
    source, raw source, source location map), or None (reported)."""
    from lucille.cobol import parse_cobol
    from lucille.cobol.api import CopybookNotFoundError, expand_copybooks
    from lucille.mock.analysis.flow_targets import normalize_flow_targets
    from lucille.mock.analysis.refusal import check_expansion_warnings
    from lucille.mock.project.discovery import copybook_not_found_hint

    raw_source = read_utf8_source(source_path)
    program_source = raw_source
    source_location_map: dict[int, tuple[str, int]] = {}
    if args.copybook_path:
        # See _cmd_fixtures's identical guard on the same call for why
        # this can raise on realistic inputs (audit finding F6).
        try:
            expansion = expand_copybooks(
                raw_source,
                copybook_paths=args.copybook_path,
                preserve_source_locations=True,
            )
        except CopybookNotFoundError as exc:
            print(f"lu mock generate: {exc}")
            print(copybook_not_found_hint(exc))
            return None
        except Exception as exc:  # noqa: BLE001 -- surfaced verbatim to the caller
            print(f"lu mock generate: {exc}")
            return None
        if _refused(check_expansion_warnings(expansion)):
            return None
        raw_source = expansion.expanded_source
        source_location_map = dict(expansion.source_location_map or {})
    from lucille.mock.analysis.cics_resp import expand_dfhvalue_source

    raw_source = activate_debugging_lines(raw_source)
    result = parse_cobol(expand_dfhvalue_source(raw_source), filename=source_path.name)
    normalize_flow_targets(result.ast)
    if not result.success or result.ast is None:
        print(f"lu mock generate: {len(result.errors)} parse error(s):")
        for error in result.errors:
            print(f"  {error}")
        return None
    return result, raw_source, program_source, source_location_map


def _checked_lines(
    result: Any, raw_source: str, program_source: str
) -> list[str] | None:
    """The whole-program refusals `run` would raise, and the normalized
    lines the scaffold reads; None (reported) when refused."""
    from lucille.cobol.api import normalize_fixed_format, strip_compiler_directives
    from lucille.mock.analysis.cics_eib import cics_eib_plan
    from lucille.mock.analysis.cics_resp import (
        expand_dfhresp,
        expand_dfhvalue,
        expansion_note,
        value_expansion_note,
    )
    from lucille.mock.analysis.linkage import address_of_sites, linkage_plan
    from lucille.mock.analysis.refusal import (
        check_cics_eib_layout,
        check_linkage_layout,
        check_source_format,
        check_unresolved_copybooks,
        check_whole_program,
    )

    # See run_static_checks: free-format source is column-chopped below.
    if _refused(check_source_format(program_source)):
        return None
    # success=True is not enough: lucille.cobol reports dropped statements
    # (unsupported verbs, multi-program units, unparsed clause leftovers)
    # as warnings on an otherwise clean parse. A scaffold built from an
    # incomplete AST would silently miss boundaries, so refuse.
    if _refused(check_whole_program(result)):
        return None
    if _refused(check_unresolved_copybooks(raw_source)):
        return None

    # See src/lucille/mock/engine/checks.py::run_static_checks for why PROCESS/CBL
    # precompiler directives must be stripped before normalizing here too.
    lines = split_source_lines(
        normalize_fixed_format(
            split_source_lines(strip_compiler_directives(raw_source))
        )
    )
    if _refused(check_linkage_layout(result.ast, lines)):
        return None
    linkage = linkage_plan(result.ast)
    if linkage is not None:
        preview_address_of, _ = address_of_sites(lines, linkage)
        _print_linkage_neutralization(
            "generate", linkage, applied=False, address_of=preview_address_of
        )

    # Same translator-exact DFHRESP / DFHVALUE expansion `run_static_checks` applies.
    lines, resp_expansions = expand_dfhresp(lines)
    if resp_expansions:
        print(f"lu mock generate: {expansion_note(resp_expansions)}")
    lines, value_expansions = expand_dfhvalue(lines)
    if value_expansions:
        print(f"lu mock generate: {value_expansion_note(value_expansions)}")
    if _refused(check_cics_eib_layout(result.ast, lines)):
        return None
    cics_eib = cics_eib_plan(result.ast, lines)
    if cics_eib is not None:
        _print_cics_eib_synthesis("generate", cics_eib, applied=False)
    return lines


def _usable_bundle(args: argparse.Namespace, bundle: Any) -> tuple[bool, Any]:
    """Drop (or refuse) a bundle with zero scenarios: (False, None) to
    refuse, else (True, the bundle or None)."""
    if (
        bundle is not None
        and not bundle.scenarios
        and not (args.with_data or args.fixtures)
    ):
        # Implicit scenario mode: degrade like a generator failure does.
        print(
            "lu mock generate: the fixture bundle has zero scenarios -- "
            "falling back to one test case per paragraph (--per-paragraph)"
        )
        bundle = None
    if bundle is not None and not bundle.scenarios:
        # Possible with --scenarios branches|all on a program with no
        # branch arms and no fixed-family (empty-input/error-status/
        # boundary-values) matches -- there is genuinely nothing to
        # scaffold a TESTCASE from. --scenarios happy (the default)
        # always produces exactly one scenario, so this cannot happen
        # there.
        print(
            "lu mock generate: the fixture bundle has zero scenarios -- "
            "nothing to scaffold. Try --scenarios happy (the default), or "
            "check the program has any branch arms/fixed-family matches at "
            "all for --scenarios branches|all to target"
        )
        return False, None
    return True, bundle


@dataclasses.dataclass
class _Scaffold:
    """The suite `generate` is writing, and what it was built from."""

    args: argparse.Namespace
    source_path: Path
    result: Any
    surface: Any
    bundle: Any
    cut_text: str = ""
    output_path: Path = Path()
    case_count: int = 0
    data_files: dict[Path, bytes] = dataclasses.field(default_factory=dict)
    #: The plans of the files `--real-file` names, checked after the parse.
    real_file_plans: list[Any] | None = None

    @property
    def program_name(self) -> Any:
        return self.result.ast.program_name

    def scaffold(
        self, lines: list[str], placeholder_pairs: list[tuple[str, str]]
    ) -> None:
        """Scaffold the .cut text, falling back to per-paragraph cases when
        an implicit scenario mode produced none."""
        from lucille.mock.dsl.generator import ProgramContext, scaffold_cut

        args, surface, program_name = self.args, self.surface, self.program_name
        # The same normalized lines + statement-start boundaries the
        # splicer's own `statement_span` uses (so a generated MOCK READ's
        # exhaustion branch can carry the program's own AT END imperative
        # verbatim -- the exact text the splice is about to delete), plus the
        # CAPTURE ARG lines each CALL boundary can safely be scaffolded with.
        config = getattr(args, "_config", None)
        program_context = ProgramContext.build(
            self.result.ast,
            lines,
            surface,
            ims_call_names=config.ims_call_names if config is not None else (),
            dli_orders=config.dli_orders if config is not None else None,
        )
        placeholders = frozenset(placeholder_pairs)
        self.cut_text = scaffold_cut(
            program_name, surface, self.bundle, placeholders, program_context
        )

        if (
            self.bundle is not None
            and not (args.with_data or args.fixtures)
            and "TESTCASE " not in self.cut_text
        ):
            # Implicit scenario mode produced nothing to run (e.g. the
            # program's entry point has no boundary to mock): the
            # per-paragraph scaffold is the more useful default here, and
            # matches what plain `generate` wrote before scenarios became
            # the default.
            print(
                "lu mock generate: no scenario could be scaffolded as a "
                "test case -- falling back to one test case per paragraph "
                "(--per-paragraph)"
            )
            self.bundle = None
            self.cut_text = scaffold_cut(
                program_name, surface, None, placeholders, program_context
            )

        self.output_path = _default_output(args, self.source_path)
        bundle = self.bundle
        if bundle is not None and "THRU" in self.cut_text:
            self.cut_text = _main_line_or_bare(
                self.source_path,
                self.output_path,
                args,
                self.cut_text,
                lambda: scaffold_cut(
                    program_name,
                    surface,
                    bundle,
                    placeholders,
                    dataclasses.replace(
                        program_context, main_line=False, _main_line={}
                    ),
                ),
            )
        self.case_count = self.cut_text.count("TESTCASE ")

    def extend(self) -> int | None:
        """Add --real links, the round-trip and real-calls cases, and the
        --real-files suite; an exit code when that fails."""
        args = self.args
        if self.case_count == 0 and self.bundle is None:
            # A suite with no TESTCASE runs as "0 run, 0 failed" and fails;
            # writing it and exiting 0 read as success (issue #275).
            print(
                f"lu mock generate: no test case to write -- no paragraph of "
                f"{self.source_path} touches a boundary to mock, so "
                f"{self.output_path} was not written. Write a TESTCASE by hand "
                f"(PERFORM the paragraph, EXPECT what it computes), or try "
                f"--scenarios"
            )
            return FINDINGS
        if args.real:
            linked = _link_real_programs(args, self.cut_text, self.output_path)
            if linked is None:
                return FINDINGS
            self.cut_text = linked
        if (
            self.bundle is not None
            and getattr(args, "scenarios", None) == "all"
            and not _wants_real_files(args)
            and not args.per_paragraph
        ):
            self._add_real_cases()
        if _wants_real_files(args):
            return self._real_file_suite()
        return None

    def _add_real_cases(self) -> None:
        # A program that writes a file and reads it back (NIST's SQ / ST
        # programs) checks its own records: one case with the file real
        # runs those checks against what it wrote.
        from lucille.mock.dsl.real_file_suite import plan_real_files, round_trip_case

        try:
            plans, _notes = plan_real_files(
                self.result.ast, self.surface, self_built=True
            )
        except Exception:  # noqa: BLE001 - an extra case, never a failed generate
            logger.debug("cannot plan real-file cases", exc_info=True)
            plans = []
        self.cut_text = round_trip_case(self.cut_text, plans)
        if not self.args.real:
            from lucille.mock.dsl.real_file_suite import real_calls_case

            calls, callee_mocks = _sibling_subprograms(
                self.source_path,
                self.surface,
                self.program_name,
                self.args,
                self.output_path,
            )
            self.cut_text = real_calls_case(self.cut_text, calls, callee_mocks)
        self.case_count = self.cut_text.count("TESTCASE ")

    def _real_file_suite(self) -> int | None:
        from lucille.mock.dsl.real_file_suite import (
            make_real_file_suite,
            plan_real_files,
        )

        args = self.args
        every = bool(getattr(args, "real_files", False))
        flag = "--real-files" if every else "--real-file"
        if args.per_paragraph:
            print(
                f"lu mock generate: {flag} needs scenario cases (each "
                "runs the program from its entry, OPENs included); drop "
                "--per-paragraph"
            )
            return USAGE
        if every:
            # an INDEXED file can be real with FROM records (loaded by key)
            plans, file_notes = plan_real_files(
                self.result.ast, self.surface, keyed=True
            )
        else:
            plans, file_notes = self.real_file_plans or [], []
        self.cut_text, self.data_files, more_notes = make_real_file_suite(
            self.cut_text,
            plans,
            str(self.program_name or self.source_path.stem),
            self.output_path,
            seed=args.seed or 0,
        )
        for note in [*file_notes, *more_notes]:
            print(f"lu mock generate: {flag}: {note}")
        for data_path, content in self.data_files.items():
            try:
                data_path.parent.mkdir(parents=True, exist_ok=True)
                data_path.write_bytes(content)
            except OSError as exc:
                print(f"lu mock generate: cannot write {data_path}: {exc}")
                return FINDINGS
        return None

    def write(self, source_location_map: dict[int, tuple[str, int]]) -> int:
        """Write the .cut and report it; the command's exit code."""
        args, output_path, case_count = self.args, self.output_path, self.case_count
        # Unlike run's auxiliary report flags, this file IS the deliverable:
        # a failed write is a failed command (same convention as export).
        if not _write_report_file(
            "generate", "-o/--output", str(output_path), self.cut_text
        ):
            return FINDINGS
        print(f"lu mock generate: wrote {case_count} test case(s) -> {output_path}")
        _json_fields(
            args,
            cutFile=str(output_path),
            testCases=case_count,
            **(
                {"dataFiles": [str(path) for path in self.data_files]}
                if _wants_real_files(args)
                else {}
            ),
        )
        _warn_asserting_nothing("generate", self.cut_text, stubs_count=True)
        _note_pending_stubs("generate", self.cut_text)
        if case_count == 0 and self.bundle is not None:
            # The bundle had scenarios (zero is refused above) yet none became
            # a TESTCASE; the empty suite would run as "0 run, 0 failed" and
            # exit 1, so report it here, where it was made (issue #150). A
            # plain `generate` on a program with no boundary to mock writes
            # an empty suite on purpose and still exits 0.
            print(
                "lu mock generate: no scenario could be scaffolded as a test "
                "case -- the file holds an empty TESTSUITE",
                file=sys.stderr,
            )
            return FINDINGS
        if self.bundle is not None:
            print(
                f"lu mock generate: data-driven from a fixture bundle "
                f"(seed={self.bundle.seed})"
            )
        _report_unsupported_boundaries(self.surface, "generate", source_location_map)
        if self.bundle is None:
            # --per-paragraph writes one case per paragraph as a starting point
            # to prune, some of which are expected to be refused.
            return OK
        return _refuse_unusable_scaffold(self.source_path, output_path, args)


def _wants_real_files(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "real_files", False) or getattr(args, "real_file", None))


def _chosen_real_files(
    names: list[str], plans: list[Any], listed: Any
) -> list[Any] | str:
    """The plans of the files `--real-file` names, or why they cannot be
    kept real. The rules are `dependencies`' own (`real_file_refusal` on
    *listed*, the program's `group_dependencies`): what that list shows as
    real-able is what this accepts."""
    from lucille.mock.analysis.dependencies import real_file_refusal

    refusal = real_file_refusal(listed, names)
    if refusal is not None:
        return refusal
    by_file = {plan.file: plan for plan in plans}
    chosen = sorted({name.strip().upper() for name in names})
    for name in chosen:
        if name not in by_file:
            return f"{name} has no OPEN, READ or WRITE to make real"
    return [by_file[name] for name in chosen]


def _checked_real_files(
    args: argparse.Namespace, ast: Any, surface: Any
) -> tuple[bool, list[Any] | None]:
    """`--real-file`'s plans, checked as soon as the program is parsed (a
    typo is reported before the slow fixture bundle): (False, None) when
    refused (reported), (True, None) without the flag."""
    if not getattr(args, "real_file", None):
        return True, None
    from lucille.mock.analysis.dependencies import group_dependencies
    from lucille.mock.dsl.real_file_suite import plan_real_files

    plans, _notes = plan_real_files(ast, surface, keyed=True)
    chosen = _chosen_real_files(args.real_file, plans, group_dependencies(ast, surface))
    if isinstance(chosen, str):
        print(f"lu mock generate: --real-file: {chosen}")
        return False, None
    return True, chosen


def _validated_placeholders(
    args: argparse.Namespace, source_path: Path
) -> list[tuple[str, str]] | None:
    """Check the flags before any parse (and apply the project config); the
    --placeholder pairs, or None (reported) when the invocation is bad."""
    # The default path is the program's existing sibling PROG.cut when
    # there is one, so writing unconditionally replaced a hand-written
    # suite with a bare scaffold (issue #201). Refuse like `init` does,
    # an explicit -o included, before any parsing.
    existing = _default_output(args, source_path)
    if existing.exists() and not args.force:
        print(
            f"lu mock generate: {existing} already exists -- pass --force "
            f"to overwrite it, -o/--output to write somewhere else, or "
            f"--fill {existing} to add only its missing mocks"
        )
        return None

    if not _check_rows_non_negative("generate", args.rows):
        return None

    if getattr(args, "real_files", False) and getattr(args, "real_file", None):
        print(
            "lu mock generate: --real-file is not valid together with "
            "--real-files -- --real-files already makes every sequential "
            "file real; name the files with --real-file alone",
            file=sys.stderr,
        )
        return None

    if args.per_paragraph and (args.with_data or args.fixtures):
        print(
            "lu mock generate: --per-paragraph is not valid together with "
            "--with-data or --fixtures -- those build one case per scenario",
            file=sys.stderr,
        )
        return None

    _apply_config_to_args(args, source_path)

    # Flag-only validation -- neither check needs the source file, so both
    # run before any parse/bundle work, same "fail fast on a bad
    # invocation" philosophy as `_cmd_generate`'s _check_input_files call.
    placeholder_pairs = _placeholder_pairs(args)
    if placeholder_pairs is None:
        return None

    if args.rows is not None and args.fixtures:
        print(
            "lu mock generate: --rows is not valid together with "
            "--fixtures -- that bundle's row count is already baked in; "
            "use --rows with --with-data's self-generating path instead",
            file=sys.stderr,
        )
        return None

    return placeholder_pairs


def _parsed_program(
    args: argparse.Namespace, source_path: Path
) -> tuple[Any, list[str], Any, dict[int, tuple[str, int]]] | None:
    """(parse result, normalized lines, boundary surface, source location
    map) of the program, or None (reported) when it is refused."""
    from lucille.mock.analysis.mock_surface import analyze
    from lucille.mock.analysis.source_map import (
        annotate_nested_sites,
        collect_scope_map,
    )

    parsed = _expand_and_parse(args, source_path)
    if parsed is None:
        return None
    result, raw_source, program_source, source_location_map = parsed
    lines = _checked_lines(result, raw_source, program_source)
    if lines is None:
        return None
    surface = analyze(result.ast)
    annotate_nested_sites(surface, collect_scope_map(result.ast, lines), lines)
    return result, lines, surface, source_location_map


def _scenario_bundle(
    args: argparse.Namespace,
    source_path: Path,
    placeholder_pairs: list[tuple[str, str]],
) -> tuple[bool, Any]:
    """The fixture bundle the cases are built from (loaded with --fixtures,
    else generated unless --per-paragraph): (False, None) when refused
    (reported), (True, None) for one case per paragraph."""
    ok, bundle = True, None
    if args.fixtures:
        ok, bundle = _load_fixtures_bundle(args)
    elif not args.per_paragraph:
        ok, bundle = _generated_bundle(args, source_path)
    if not ok:
        return False, None
    if placeholder_pairs:
        _warn_unmatched_placeholders(bundle, placeholder_pairs)
    return _usable_bundle(args, bundle)


def _cmd_generate(args: argparse.Namespace) -> int:
    source_path = Path(args.program)
    if not _check_input_files("lu mock generate", source_path):
        return FINDINGS

    if args.fill is not None:
        return _generate_fill(args, source_path)

    placeholder_pairs = _validated_placeholders(args, source_path)
    if placeholder_pairs is None:
        return FINDINGS

    program = _parsed_program(args, source_path)
    if program is None:
        return FINDINGS
    result, lines, surface, source_location_map = program
    ok, real_file_plans = _checked_real_files(args, result.ast, surface)
    if not ok:
        return USAGE

    ok, bundle = _scenario_bundle(args, source_path, placeholder_pairs)
    if not ok:
        return FINDINGS

    scaffold = _Scaffold(
        args=args,
        source_path=source_path,
        result=result,
        surface=surface,
        bundle=bundle,
        real_file_plans=real_file_plans,
    )
    scaffold.scaffold(lines, placeholder_pairs)
    failed = scaffold.extend()
    if failed is not None:
        return failed
    return scaffold.write(source_location_map)


def _sibling_subprograms(
    source_path: Path,
    surface: object,
    program_name: str | None,
    args: argparse.Namespace,
    output_path: Path,
) -> tuple[dict[str, str], list[str]]:
    """The programs `source_path` CALLs statically (transitively) whose
    source sits next to it (`<NAME>.cbl`, `.cob`, ... in its folder) and
    that can be linked for real: (name -> path relative to the `.cut`,
    placeholder MOCK blocks for the boundaries of those programs), for
    `real_calls_case`."""
    from lucille.mock.analysis.real_programs import (
        PreparedReal,
        RealSpec,
        prepare_real_program,
    )
    from lucille.mock.dsl.generator import directive_snippet
    from lucille.mock.model import MockCategory
    from lucille.mock.project.discovery import sibling_source

    found: dict[str, str] = {}
    prepared_all: list[PreparedReal] = []
    own = (program_name or source_path.stem).upper()
    todo = [surface]
    while todo:
        current = todo.pop()
        for site in getattr(current, "boundary_sites", []):
            if site.category is not MockCategory.CALL or getattr(site, "is_mq", False):
                continue
            name = str(site.keys[0] if site.keys else "").strip().upper()
            if not name or name == own or name in found:
                continue
            path = sibling_source(name, source_path)
            if path is None:
                continue
            try:
                prepared, _reasons = prepare_real_program(
                    RealSpec(name, path.resolve(), 0), args.copybook_path
                )
            except Exception:  # noqa: BLE001 - an extra case, never a failed generate
                logger.debug(
                    "cannot prepare sibling subprogram %s", name, exc_info=True
                )
                prepared = None
            if prepared is None:
                continue
            found[name] = Path(
                os.path.relpath(path.resolve(), output_path.resolve().parent)
            ).as_posix()
            prepared_all.append(prepared)
            todo.append(prepared.surface)
    # A program the entry CALLs that a real program CALLs too would be
    # spliced in the real one from the other cases' MOCK (with CAPTURE
    # targets only the entry declares): no real-calls case then.
    entry_calls = {
        str(site.keys[0]).strip().upper()
        for site in getattr(surface, "boundary_sites", [])
        if site.category is MockCategory.CALL and site.keys
    }
    for prepared in prepared_all:
        for site in prepared.surface.boundary_sites:
            if (
                site.category is MockCategory.CALL
                and site.keys
                and str(site.keys[0]).strip().upper() in entry_calls
            ):
                return {}, []
    mocks: list[str] = []
    for prepared in prepared_all:
        for site in prepared.surface.boundary_sites:
            if site.category is None or (
                site.category is MockCategory.CALL
                and any(key.upper() in found for key in site.keys)
            ):
                continue
            snippet = directive_snippet(
                site,
                prepared.surface,
                prepared.file_status_fields,
            )
            if snippet is not None:
                mocks.append(snippet)
    return found, mocks


def _link_real_programs(
    args: argparse.Namespace, cut_text: str, output_path: Path
) -> str | None:
    """`generate --real`: the scaffold rewritten into a load-module suite,
    or None (after printing why) when a subprogram cannot be linked."""
    from lucille.cobol import parse_cobol
    from lucille.mock.analysis.real_programs import RealSpec, prepare_real_program
    from lucille.mock.dsl.module_suite import RealLink, link_real_programs

    links: list[RealLink] = []
    for raw in args.real:
        path = Path(raw).resolve()
        if not path.is_file():
            print(f"lu mock generate: --real {raw}: no such file")
            return None
        try:
            text = read_utf8_source(path)
        except SourceEncodingError as exc:
            print(f"lu mock generate: --real {raw}: {exc}")
            return None
        name = getattr(parse_cobol(text, filename=path.name).ast, "program_name", "")
        if not name:
            print(f"lu mock generate: --real {raw}: no PROGRAM-ID found")
            return None
        prepared, reasons = prepare_real_program(
            RealSpec(str(name), path, 0), args.copybook_path
        )
        if prepared is None:
            for reason in reasons:
                print(f"lu mock generate: refused ({reason.code}): {reason.message}")
            return None
        links.append(RealLink(prepared))
    linked, notes = link_real_programs(cut_text, links, output_path.resolve())
    for note in notes:
        print(f"lu mock generate: {note}")
    return linked


def _note_pending_stubs(command: str, cut_text: str) -> None:
    """Name the cases that assert nothing yet but hold `*> STUB EXPECT`
    comments: `generate` leaves them out of its "asserts nothing" warning,
    while `lint` reports them as NO_ASSERTION until the stubs are recorded,
    so without this line the two counts disagree with no explanation."""
    from lucille.mock.dsl.parser import CutParseError, parse_cut
    from lucille.mock.engine.checks import stub_case_lines

    try:
        suite = parse_cut(cut_text)
    except CutParseError:
        return
    stubbed = stub_case_lines(cut_text, suite)
    pending: list[str] = []
    seen: set[int] = set()
    for case in suite.test_cases:
        if case.assertion_count or not case.line or case.line in seen:
            continue
        seen.add(case.line)
        if case.line in stubbed:
            pending.append(f'.cut line {case.line}: TESTCASE "{case.name}"')
    if not pending:
        return
    print(
        f"lu mock {command}: {len(pending)} test case(s) have no EXPECT yet, "
        "only `*> STUB EXPECT` comments; `lu mock lint` reports them as "
        "NO_ASSERTION until `lu mock run --record-expectations` turns the "
        "comments into EXPECTs:"
    )
    for label in pending:
        print(f"  {label}")


def _refused_cases(source_path: Path, cut_path: Path, cut_text: str, args: Any) -> int:
    """How many of `cut_text`'s test cases `lint` refuses (all of them on a
    whole-program refusal), checked through a scratch copy at `cut_path`'s
    location."""
    from lucille.mock.engine.checks import run_static_checks

    scratch = cut_path.with_name(f".{cut_path.name}.main-line-check")
    try:
        scratch.parent.mkdir(parents=True, exist_ok=True)
        scratch.write_text(cut_text, encoding="utf-8")
        checked = run_static_checks(source_path, scratch, args.copybook_path)
    finally:
        scratch.unlink(missing_ok=True)
    cases = len(checked.suite.test_cases) if checked.suite is not None else 0
    if checked.problems:
        return max(cases, 1)
    return len(checked.unmocked_reasons)


def _main_line_or_bare(
    source_path: Path,
    cut_path: Path,
    args: Any,
    main_line: str,
    bare: Callable[[], str],
) -> str:
    """`main_line` (cases PERFORMing THRU the program's last paragraph,
    `ProgramContext.main_line_thru`) unless `lint` refuses more of its
    cases than of `bare()`'s, the same scenarios with a bare PERFORM of
    the entry. Running the whole main line reaches more of the program,
    and with it statements no generated MOCK can replace (NIST IX217A: a
    WRITE INVALID KEY with no END-WRITE), where the shorter case ran."""
    refused = _refused_cases(source_path, cut_path, main_line, args)
    if refused == 0:
        return main_line
    alternative = bare()
    if _refused_cases(source_path, cut_path, alternative, args) < refused:
        print(
            "lu mock generate: note: running the whole main line (PERFORM "
            "THRU the last paragraph) would reach statements lint refuses -- "
            "the cases PERFORM their entry paragraph alone instead",
            file=sys.stderr,
        )
        return alternative
    return main_line


def _refuse_unusable_scaffold(source_path: Path, cut_path: Path, args: Any) -> int:
    """Lint what `generate` just wrote and fail on any refusal no MOCK
    block can fix (issue #231): `generate` knows the PERFORM target of every
    case it writes, so a happy-path case whose entry point reaches an
    unsafe STOP RUN (UNSUPPORTED_TERMINATOR_LAYOUT) is known to be unusable
    here, not only at the next `lint`/`run`. Mirrors `--fill`'s own closing
    check; UNMOCKED_* refusals are left to `generate --fill`."""
    from lucille.mock.engine.checks import run_static_checks

    checked = run_static_checks(source_path, cut_path, args.copybook_path)
    per_case = {
        f"refused ({r.code}): {r.message}"
        for reasons in checked.unmocked_reasons.values()
        for r in reasons
    }
    remaining: list[str] = []
    cases = checked.suite.test_cases if checked.suite is not None else []
    for index, reasons in sorted(checked.unmocked_reasons.items()):
        case = cases[index] if index < len(cases) else None
        where = (
            f'.cut line {case.line}: TESTCASE "{case.name}" '
            if case is not None and case.line
            else ""
        )
        remaining.extend(
            f"{where}refused ({r.code}): {r.message}"
            for r in reasons
            # An UNMOCKED_* refusal with no suggested MOCK is one no MOCK
            # can fix (a site that cannot be spliced where it stands).
            if not (r.code.startswith("UNMOCKED_") and r.suggested_fix)
        )
    remaining.extend(
        problem
        for problem in checked.problems
        if not problem.startswith("  ") and problem not in per_case
    )
    if not remaining:
        return OK
    for problem in remaining:
        print(f"lu mock generate: {problem}")
    print(
        f"lu mock generate: {cut_path} was written, but `lint` refuses it "
        f"for the reason(s) above -- no MOCK block can fix them",
        file=sys.stderr,
    )
    return FINDINGS


def register_generate(
    subparsers: argparse._SubParsersAction[Any],
) -> None:
    """Add `lu mock generate` to the top-level parser."""
    generate_parser = subparsers.add_parser(
        "generate", help="Scaffold a starter .cut file from a COBOL program"
    )
    generate_parser.add_argument("program")
    generate_parser.add_argument(
        "-o",
        "--output",
        help=(
            "Where to write the .cut file (default: tests/<folder>/<program>.cut, "
            "mirroring the program's folder; beside the program when it "
            "already has a <program>.cut there)"
        ),
    )
    generate_parser.add_argument(
        "--name",
        type=_suite_name,
        help="Name a second suite for the program: writes <program>.<NAME>.cut",
    )
    generate_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the output .cut file if it already exists",
    )
    generate_parser.add_argument(
        "--fill",
        metavar="CUT_FILE",
        help=(
            "Insert only the missing MOCK blocks an existing .cut file's "
            "test cases need (from the same UNMOCKED_* analysis 'lint' "
            "runs), writing back to CUT_FILE in place. Every existing "
            "directive, EXPECT, VERIFY, and comment is left untouched -- "
            "an existing MOCK block is never edited even if its body is "
            "empty or wrong. Mutually exclusive with -o/--output, "
            "--with-data, and --fixtures."
        ),
    )
    add_copybook_path(generate_parser)
    generate_parser.add_argument(
        "--extra-copybook-path",
        action="append",
        help=(
            "Directory to search for copybooks after the --copybook-path / "
            "config file list (repeatable; adds to it instead of replacing it)"
        ),
    )
    generate_parser.add_argument(
        "--with-data",
        action="store_true",
        help=(
            "Data-driven mode, the default: one TESTCASE per scenario from "
            "a lu cobol fixture bundle, mock bodies built from its own "
            "generated data. Passing it explicitly makes a generator "
            "failure fatal instead of falling back to --per-paragraph. "
            "Calls lucille cobol's Python API directly unless --fixtures is "
            "also given. See "
            "design/cobol/plans/2026-08-02-program-data-generation-implementation.md's "
            "Phase 8"
        ),
    )
    generate_parser.add_argument(
        "--per-paragraph",
        action="store_true",
        help=(
            "One TESTCASE per paragraph that touches a boundary, with "
            "placeholder mock bodies, instead of one per scenario. Useful "
            "for isolating a leaf paragraph. Not valid with --with-data or "
            "--fixtures"
        ),
    )
    generate_parser.add_argument(
        "--fixtures",
        help=(
            "Consume a pre-generated fixture bundle JSON file (e.g. from "
            "lucille cobol's own 'gen-fixtures --format json') instead of "
            "calling lucille cobol's Python API. Implies --with-data"
        ),
    )
    generate_parser.add_argument(
        "--seed",
        type=int,
        help=(
            "Seed for the fixture bundle's random data generation "
            "(--with-data only, ignored with --fixtures). Omit to draw one; "
            "the bundle always reports which seed it used"
        ),
    )
    generate_parser.add_argument(
        "--scenarios",
        choices=["happy", "branches", "all"],
        default="happy",
        help=(
            "Scenario strategy for the fixture bundle (--with-data only, "
            "ignored with --fixtures): happy (one unconstrained scenario, "
            "default), branches (one scenario per reachable/satisfiable "
            "branch arm), all (branches + fixed empty-input/error-status/"
            "boundary-values families). Mirrors lucille cobol's own "
            "gen-fixtures --scenarios flag"
        ),
    )
    generate_parser.add_argument(
        "--rows",
        type=int,
        help=(
            "Rows to generate per data table on the --with-data "
            "self-generating path (generator default; invalid together "
            "with --fixtures, whose row count is already baked into the "
            "bundle). A scenario family that pins its own row count "
            "(e.g. --scenarios all's fixed 'empty input' family) ignores "
            "this and always generates zero rows for that scenario"
        ),
    )
    generate_parser.add_argument(
        "--placeholder",
        action="append",
        default=[],
        metavar="CATEGORY:KEY",
        help=(
            "Downgrade this boundary's mock body to its ordinary "
            "placeholder instead of bundle-seeded data (repeatable; the "
            "fixture stays mocked, just without generated data; valid "
            "with --with-data or --fixtures; an unmatched pair warns on "
            "stderr rather than silently doing nothing)"
        ),
    )
    generate_parser.add_argument(
        "--real",
        action="append",
        default=[],
        metavar="SUBPROGRAM.cbl",
        help=(
            "Load-module suite: run this subprogram for real instead of "
            "mocking its CALL (repeatable; USE REAL CALL). Its CALL "
            "mocks become USE REAL CALL lines and every boundary of the "
            "subprogram gets a placeholder MOCK in BEFORE-EACH"
        ),
    )
    generate_parser.add_argument(
        "--real-files",
        action="store_true",
        help=(
            "Integration tests level 2: make every sequential file real. "
            "Each scenario's generated READ records are written to a data "
            "file (encoded with the FD record layout) and staged with USE "
            "REAL FILE ... FROM; each output file gets an EXPECT FILE "
            "recorded by run --record-expectations. Indexed and relative "
            "files stay mocked (see design/mock/2026-11-06-real-files-and-job-runs-"
            "design.md)"
        ),
    )
    generate_parser.add_argument(
        "--real-file",
        action="append",
        default=[],
        metavar="FILE",
        help=(
            "Like --real-files, for the named file only (repeatable; the FD "
            "name, e.g. CUST-IN): the other files stay mocked. A file named "
            "in the same OPEN or CLOSE as another must be real together "
            "with it. 'lu mock dependencies PROG.cbl' lists the files "
            "that can be real"
        ),
    )
    add_format(
        generate_parser,
        (
            "Print one JSON document on stdout instead of text: exit code, "
            "the .cut file written and its test case count, structured "
            "problems (refusal code, message), and the text output as messages"
        ),
    )
    generate_parser.set_defaults(func=_cmd_generate)
