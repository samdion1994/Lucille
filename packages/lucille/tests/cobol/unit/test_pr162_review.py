"""Review of PR 162: the per-bundle value cache must give what a fresh
factory per boundary gives, and nearest-first copybook order must keep
lucille's bundled stand-ins behind every real member."""

from __future__ import annotations

import os
import random
from pathlib import Path

import pytest

from lucille.cobol.analysis.boundary_inventory import BoundaryInventoryAnalyzer
from lucille.cobol.generators import program_fixtures
from lucille.cobol.generators.program_fixtures import ProgramFixtureGenerator
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.layout.program import ProgramLayoutIndex
from lucille.cobol.layout.values import ValueFactory
from tests.cobol._builders import FAIL_FAST, parse

_TWO_SITES = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. TWOSITE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 R VALUE 'AB'.
          05 FILLER PIC X.
          05 C PIC X.
       01 WS-N PIC 9.
       PROCEDURE DIVISION.
       MAIN-PARA.
           ACCEPT WS-N.
           IF WS-N > 5
              DISPLAY 'BIG'
           END-IF.
           CALL 'NOWHERE' USING R.
           CALL 'NOWHERE' USING C.
           DISPLAY C.
           GOBACK.
"""


def _bundle(uncached: bool, monkeypatch: pytest.MonkeyPatch) -> str:
    if uncached:

        def fresh(self, bundle_seed, category, key):  # type: ignore[no-untyped-def]
            rng = random.Random(program_fixtures._sub_seed(bundle_seed, category, key))
            return ValueFactory(rng, self.options)

        monkeypatch.setattr(ProgramFixtureGenerator, "_factory_for", fresh)
    result = parse(_TWO_SITES, recovery=FAIL_FAST, filename="twosite.cbl")
    assert result.ast is not None, result.errors
    index = ProgramLayoutIndex.build(result.ast)
    report = BoundaryInventoryAnalyzer().analyze(result.ast, index)
    bundle = ProgramFixtureGenerator().generate_with_scenarios(
        result.ast, index, report, mode="branches", seed=7
    )
    return repr(bundle)


def test_cached_values_match_a_fresh_factory_per_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cached = _bundle(False, monkeypatch)
    assert cached == _bundle(True, monkeypatch)


def test_a_differing_call_is_answered_as_a_fresh_factory_would() -> None:
    from lucille.cobol.layout.fields import FieldCategory, FieldSpec

    def spec(size: int) -> FieldSpec:
        return FieldSpec(
            name="C",
            path=("R", "C"),
            column="C",
            level=5,
            picture=f"X({size})",
            usage="DISPLAY",
            category=FieldCategory.ALPHANUMERIC,
            size=size,
            integer_digits=0,
            decimal_digits=0,
            is_signed=False,
        )

    seed, options = 11, DataGeneratorOptions()
    a, b = spec(4), spec(9)
    cached = program_fixtures._CachedValueFactory(seed, options)

    def fresh(calls: list[tuple[FieldSpec, int]]) -> list[str]:
        factory = ValueFactory(random.Random(seed), options)
        return [factory.value_for(spec, row) for spec, row in calls]

    for session in ([(a, 0), (a, 1)], [(b, 0), (a, 0)], [(a, 0), (a, 0)]):
        cached.start_session()
        got = [cached.value_for(spec, row) for spec, row in session]
        assert got == fresh(session), session


def test_nearest_order_keeps_bundled_stand_ins_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.preprocess import path_resolver
    from lucille.cobol.preprocess.models import CopybookSearchPath
    from lucille.cobol.preprocess.path_resolver import PathResolver

    # The program sits nearer the "install" than the real member does.
    install = tmp_path / "app" / ".venv" / "lucille" / "copybooks"
    install.mkdir(parents=True)
    (install / "CMQMDV.cpy").write_text("           10 STAND-IN PIC X.\n")
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "CMQMDV.cpy").write_text("           10 REAL PIC X.\n")
    program = tmp_path / "app" / "src" / "P.cbl"
    program.parent.mkdir(parents=True)
    program.write_text("       PROGRAM-ID. P.\n")
    monkeypatch.setenv("LUCILLE_COPYBOOK_ORDER", "nearest")
    monkeypatch.setattr(
        path_resolver,
        "_BUNDLED_COPYBOOK_ROOT",
        os.path.normcase(os.path.join(str(tmp_path / "app" / ".venv" / "lucille"), "")),
    )
    resolver = PathResolver(CopybookSearchPath(directories=[str(shared), str(install)]))
    assert Path(resolver.resolve("CMQMDV", exclude=[str(program)])).parent == shared
    resolver = PathResolver(CopybookSearchPath(directories=[str(shared), str(install)]))
    found = resolver.resolve("cmqmdv", exclude=[str(program)])
    assert Path(found).parent == shared


def test_a_real_case_variant_beats_an_exact_bundled_stand_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.preprocess import path_resolver
    from lucille.cobol.preprocess.models import CopybookSearchPath
    from lucille.cobol.preprocess.path_resolver import PathResolver

    bundled = tmp_path / "pkg" / "lucille" / "copybooks"
    bundled.mkdir(parents=True)
    (bundled / "CMQMDV.cpy").write_text("           10 STAND-IN PIC X.\n")
    real = tmp_path / "copy"
    real.mkdir()
    (real / "cmqmdv.cpy").write_text("           10 REAL PIC X.\n")
    monkeypatch.delenv("LUCILLE_COPYBOOK_ORDER", raising=False)
    monkeypatch.setattr(
        path_resolver,
        "_BUNDLED_COPYBOOK_ROOT",
        os.path.normcase(os.path.join(str(tmp_path / "pkg" / "lucille"), "")),
    )
    config = CopybookSearchPath(directories=[str(real), str(bundled)])
    assert Path(PathResolver(config).resolve("CMQMDV")).parent == real
    (real / "cmqmdv.cpy").unlink()
    assert Path(PathResolver(config).resolve("CMQMDV")).parent == bundled


def test_the_real_folder_probe_computes_no_suggestions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lucille.cobol.preprocess import path_resolver
    from lucille.cobol.preprocess.models import CopybookSearchPath
    from lucille.cobol.preprocess.path_resolver import PathResolver

    bundled = tmp_path / "pkg" / "lucille" / "copybooks"
    bundled.mkdir(parents=True)
    (bundled / "CMQMDV.cpy").write_text("           10 STAND-IN PIC X.\n")
    real = tmp_path / "copy"
    real.mkdir()
    (real / "OTHER.cpy").write_text("           10 X PIC X.\n")
    monkeypatch.setattr(
        path_resolver,
        "_BUNDLED_COPYBOOK_ROOT",
        os.path.normcase(os.path.join(str(tmp_path / "pkg" / "lucille"), "")),
    )
    calls: list[str] = []
    real_suggest = path_resolver.suggest_similar_copybooks

    def counting(name, config):  # type: ignore[no-untyped-def]
        calls.append(name)
        return real_suggest(name, config)

    monkeypatch.setattr(path_resolver, "suggest_similar_copybooks", counting)
    config = CopybookSearchPath(directories=[str(real), str(bundled)])
    assert Path(PathResolver(config).resolve("CMQMDV")).parent == bundled
    assert calls == []
