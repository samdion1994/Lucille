"""#203: JCL parsing stays linear on deparameterized / SET-heavy and repeated-INCLUDE decks."""

from __future__ import annotations

import time

from lucille.core.lines import split_source_lines
from lucille.jcl.include_loader import DictMemberLoader, resolve_includes_with_origins
from lucille.jcl.parser import parse_jcl


def test_many_steps_and_set_symbols_parse_without_quadratic_stall() -> None:
    """A job with many SET symbols (including forward/cyclic refs) and many
    steps must not re-run O(K^2) SET pre-resolution on every step."""
    lines = ["//DEPARAM JOB (ACCT),'TEST'"]
    # 80 chained/independent SETs plus a 2-symbol cycle
    lines.append("// SET CYCA=&CYCB.")
    lines.append("// SET CYCB=&CYCA.")
    lines.append("// SET BASE=PROD")
    for i in range(80):
        lines.append(f"// SET S{i}=&BASE..Q{i}")
    # 150 steps sharing the SET snapshot, then one redefinition + 50 more steps
    for i in range(150):
        lines.append(f"//STEP{i:03d} EXEC PGM=P{i:03d}")
        lines.append(f"//IN DD DSN=&S{i % 80}..DATA,DISP=SHR")
    lines.append("// SET BASE=TEST")
    for i in range(150, 200):
        lines.append(f"//STEP{i:03d} EXEC PGM=P{i:03d}")
        lines.append("//IN DD DSN=&BASE..FINAL,DISP=SHR")
    source = "\n".join(lines) + "\n"

    started = time.monotonic()
    job = parse_jcl(source)
    elapsed = time.monotonic() - started

    assert elapsed < 3.0
    assert len(job.steps) == 200
    assert job.steps[0].dd_statements[0].dataset_name == "PROD.Q0.DATA"
    assert job.steps[150].dd_statements[0].dataset_name == "TEST.FINAL"


def test_repeated_includes_with_and_without_nested_includes_are_fast() -> None:
    """Repeated INCLUDEs (plain members without INCLUDE/SET and nested ones)
    reuse excluded-record scans and preserve line origins."""
    plain = "//DD1 DD DSN=PROD.A,DISP=SHR\n//DD2 DD DSN=PROD.B,DISP=SHR\n"
    nested = "// INCLUDE MEMBER=LEAF\n//DD3 DD DSN=PROD.C,DISP=SHR\n"
    loader = DictMemberLoader({"LEAF": plain, "MID": nested})
    lines = ["//J1 JOB 1", "//S1 EXEC PGM=IEFBR14"]
    lines.extend("// INCLUDE MEMBER=MID" for _ in range(100))
    source = "\n".join(lines) + "\n"

    started = time.monotonic()
    expanded, origins = resolve_includes_with_origins(source, loader)
    elapsed = time.monotonic() - started

    assert elapsed < 2.0
    assert expanded.count("PROD.A") == 100
    assert expanded.count("PROD.C") == 100
    assert len(origins) == len(split_source_lines(expanded))
    assert any(o.member == "LEAF" for o in origins)
    assert any(o.member == "MID" for o in origins)
