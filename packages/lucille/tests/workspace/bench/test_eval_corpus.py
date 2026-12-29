"""Unit and CLI tests for offline COBOL comprehension eval benchmark."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.cli import main as lucille_main
from lucille.workspace.bench.eval_corpus import (
    ANSWER_EXACT_SCALAR,
    ANSWER_STRUCTURED,
    ANSWER_SYMBOL_SET,
    EVAL_CATEGORIES,
    EvalDataset,
    EvalItem,
    generate_eval_dataset,
    load_eval_dataset,
    load_eval_predictions,
    score_eval_predictions,
)

_MAIN_COBOL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYMAIN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-EMP-REC.
           05  WS-EMP-ID         PIC X(4).
           05  WS-EMP-PAY        PIC 9(5).
           05  WS-EMP-FLAG       PIC X(1).
               88  EMP-ACTIVE    VALUE 'Y'.
       01  WS-TOTAL              PIC 9(7) VALUE 0.
       PROCEDURE DIVISION.
       1000-MAIN.
           MOVE '0001' TO WS-EMP-ID.
           MOVE 10000 TO WS-EMP-PAY.
           MOVE 'Y' TO WS-EMP-FLAG.
           PERFORM 2000-CALC.
           CALL 'PAYSUB' USING WS-EMP-REC.
           STOP RUN.
       2000-CALC.
           IF WS-EMP-PAY > 5000
               IF EMP-ACTIVE
                   ADD WS-EMP-PAY TO WS-TOTAL
               ELSE
                   MOVE 0 TO WS-TOTAL
               END-IF
           END-IF.
           PERFORM 3000-LOG.
       3000-LOG.
           DISPLAY WS-TOTAL.
       9999-ORPHAN.
           DISPLAY 'NEVER REACHED'.
"""

_SUB_COBOL = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYSUB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY PAYCPY.
       PROCEDURE DIVISION.
       0000-START.
           MOVE 42 TO CP-CODE.
           DISPLAY CP-CODE.
           GOBACK.
"""

_COPYBOOK = """\
       01  CP-REC.
           05  CP-CODE           PIC 9(4).
           05  CP-LABEL          PIC X(6).
"""


def _build_sample_repo(
    root: Path, *, include_broken: bool = False
) -> tuple[Path, Path]:
    src = root / "src"
    cpy = root / "copybooks"
    src.mkdir(parents=True)
    cpy.mkdir(parents=True)
    (src / "PAYMAIN.cbl").write_text(_MAIN_COBOL, encoding="utf-8")
    (src / "PAYSUB.cbl").write_text(_SUB_COBOL, encoding="utf-8")
    (cpy / "PAYCPY.cpy").write_text(_COPYBOOK, encoding="utf-8")
    if include_broken:
        (src / "BROKEN.cbl").write_text("NOT VALID COBOL AT ALL\n", encoding="utf-8")
    return root, cpy


def test_generate_dataset_all_categories_and_determinism(tmp_path: Path) -> None:
    repo, cpy = _build_sample_repo(tmp_path / "repo", include_broken=True)

    ds1 = generate_eval_dataset(repo, copybook_paths=[cpy])
    ds2 = generate_eval_dataset(repo, copybook_paths=[cpy])

    assert ds1.to_json() == ds2.to_json()
    assert ds1.to_jsonl() == ds2.to_jsonl()
    assert ds1.programs_analyzed == 2
    assert ds1.categories == list(EVAL_CATEGORIES)
    assert any("BROKEN.cbl" in c for c in ds1.caveats)

    by_cat: dict[str, list[EvalItem]] = {}
    for item in ds1.items:
        by_cat.setdefault(item.category, []).append(item)
        assert item.id
        assert item.program in {"PAYMAIN", "PAYSUB"}
        assert item.source_file.startswith("src/")
        assert item.question
        assert item.evidence, f"missing evidence on {item.id}"
        assert all(":" in ev for ev in item.evidence)

    assert set(by_cat) == set(EVAL_CATEGORIES)

    # callers: paragraph callers and cross-program caller
    caller_map = {(i.program, i.subject): i for i in by_cat["callers"]}
    assert caller_map[("PAYMAIN", "2000-CALC")].expected == ["1000-MAIN"]
    assert caller_map[("PAYMAIN", "3000-LOG")].expected == ["2000-CALC"]
    assert caller_map[("PAYSUB", "PROGRAM:PAYSUB")].expected == ["PAYMAIN"]

    # dead_code: PAYMAIN has 9999-ORPHAN, PAYSUB is clean
    dead_map = {i.program: i for i in by_cat["dead_code"]}
    assert dead_map["PAYMAIN"].expected == ["9999-ORPHAN"]
    assert dead_map["PAYSUB"].expected == []

    # field_usage: writers & readers (ADD WS-EMP-PAY TO WS-TOTAL both reads and writes WS-TOTAL)
    field_map = {(i.program, i.subject): i for i in by_cat["field_usage"]}
    assert field_map[("PAYMAIN", "WS-TOTAL:writers")].expected == ["2000-CALC"]
    assert field_map[("PAYMAIN", "WS-TOTAL:readers")].expected == [
        "2000-CALC",
        "3000-LOG",
    ]
    # copybook-expanded field in PAYSUB
    assert field_map[("PAYSUB", "CP-CODE:writers")].expected == ["0000-START"]
    assert field_map[("PAYSUB", "CP-CODE:readers")].expected == ["0000-START"]

    # record_layout: 01 record byte length + elementary offset/length
    layout_map = {(i.program, i.subject): i for i in by_cat["record_layout"]}
    rec_item = layout_map[("PAYMAIN", "WS-EMP-REC")]
    assert rec_item.answer_kind == ANSWER_EXACT_SCALAR
    assert rec_item.expected == 10
    pay_item = layout_map[("PAYMAIN", "WS-EMP-REC.WS-EMP-PAY")]
    assert pay_item.answer_kind == ANSWER_STRUCTURED
    assert pay_item.expected == {"byte_offset": 4, "byte_length": 5}
    cp_item = layout_map[("PAYSUB", "CP-REC.CP-LABEL")]
    assert cp_item.expected == {"byte_offset": 4, "byte_length": 6}

    # complexity: 2000-CALC has two nested IFs -> McCabe 3
    comp_map = {(i.program, i.subject): i for i in by_cat["complexity"]}
    assert comp_map[("PAYMAIN", "2000-CALC")].expected == 3
    assert comp_map[("PAYMAIN", "2000-CALC")].answer_kind == ANSWER_EXACT_SCALAR

    # calls: PAYMAIN calls PAYSUB, PAYSUB calls nothing
    calls_map = {i.program: i for i in by_cat["calls"]}
    assert calls_map["PAYMAIN"].expected == ["PAYSUB"]
    assert calls_map["PAYSUB"].expected == []


def test_generate_category_filter_and_balanced_limit(tmp_path: Path) -> None:
    repo, cpy = _build_sample_repo(tmp_path / "repo")

    limited = generate_eval_dataset(repo, limit=6, copybook_paths=[cpy])
    assert len(limited.items) == 6
    # Round-robin across all 6 categories yields 1 item per category.
    assert {item.category for item in limited.items} == set(EVAL_CATEGORIES)

    filtered = generate_eval_dataset(
        repo, categories=["dead_code,calls"], copybook_paths=[cpy]
    )
    assert filtered.categories == ["dead_code", "calls"]
    assert {item.category for item in filtered.items} == {"dead_code", "calls"}

    with pytest.raises(ValueError, match="unknown eval category"):
        generate_eval_dataset(repo, categories=["bogus"])

    with pytest.raises(ValueError, match="at least one eval category"):
        generate_eval_dataset(repo, categories=[" , "])

    with pytest.raises(ValueError, match="positive integer"):
        generate_eval_dataset(repo, limit=0)

    with pytest.raises(ValueError, match="not a directory"):
        generate_eval_dataset(tmp_path / "missing")


def test_score_eval_predictions_perfect_partial_and_edge_cases() -> None:
    items = [
        EvalItem(
            id="callers:P:1",
            program="P",
            source_file="P.cbl",
            category="callers",
            subject="2000-CALC",
            question="Who calls 2000-CALC?",
            answer_kind=ANSWER_SYMBOL_SET,
            expected=["1000-MAIN", "1500-INIT"],
            evidence=["P.cbl:10"],
        ),
        EvalItem(
            id="dead_code:P:2",
            program="P",
            source_file="P.cbl",
            category="dead_code",
            subject="P",
            question="Dead paragraphs?",
            answer_kind=ANSWER_SYMBOL_SET,
            expected=[],
            evidence=["P.cbl:5"],
        ),
        EvalItem(
            id="complexity:P:3",
            program="P",
            source_file="P.cbl",
            category="complexity",
            subject="2000-CALC",
            question="Complexity of 2000-CALC?",
            answer_kind=ANSWER_EXACT_SCALAR,
            expected=4,
            evidence=["P.cbl:20"],
        ),
        EvalItem(
            id="record_layout:P:4",
            program="P",
            source_file="P.cbl",
            category="record_layout",
            subject="REC.AMT",
            question="Offset and length of REC.AMT?",
            answer_kind=ANSWER_STRUCTURED,
            expected={"byte_offset": 8, "byte_length": 5},
            evidence=["P.cbl:3"],
        ),
        EvalItem(
            id="calls:P:5",
            program="P",
            source_file="P.cbl",
            category="calls",
            subject="P",
            question="External calls?",
            answer_kind=ANSWER_SYMBOL_SET,
            expected=["SUBA"],
            evidence=["P.cbl:30"],
        ),
    ]
    dataset = EvalDataset(
        repo="/repo",
        categories=["callers", "dead_code", "record_layout", "complexity", "calls"],
        programs_analyzed=1,
        items=items,
    )

    # Perfect predictions (including case-insensitive symbols & string scalar)
    perfect = score_eval_predictions(
        dataset,
        {
            "callers:P:1": ["1500-init", "1000-main"],
            "dead_code:P:2": [],
            "complexity:P:3": "4",
            "record_layout:P:4": {"byte_offset": 8, "byte_length": 5},
            "calls:P:5": "suba",
        },
    )
    assert perfect.exact_match_count == 5
    assert perfect.exact_match_rate == 1.0
    assert perfect.micro_f1 == 1.0
    assert perfect.macro_f1 == 1.0
    assert perfect.unanswered_count == 0
    assert perfect.hallucinated_count == 0
    assert perfect.diffs == []

    # Mixed predictions: partial overlap, hallucination on empty set, wrong scalar,
    # partial structured with extra key, unanswered item, and unknown extra id
    mixed = score_eval_predictions(
        dataset,
        {
            "callers:P:1": ["1000-MAIN", "9999-FAKE"],
            "dead_code:P:2": ["GHOST-PARA"],
            "complexity:P:3": 7,
            "record_layout:P:4": {"byte_offset": 8, "byte_length": 99, "extra": 1},
            # calls:P:5 intentionally omitted -> unanswered
            "unknown:X:999": ["NOPE"],
        },
    )
    assert mixed.total_items == 5
    assert mixed.answered_count == 4
    assert mixed.unanswered_count == 1
    assert mixed.exact_match_count == 0
    assert mixed.unknown_prediction_ids == ["unknown:X:999"]
    assert mixed.hallucinated_items == 4
    assert mixed.hallucinated_count == 5  # 4 per-item + 1 unknown id
    assert len(mixed.diffs) == 5

    diff_by_id = {d.id: d for d in mixed.items}
    assert diff_by_id["callers:P:1"].precision == pytest.approx(0.5)
    assert diff_by_id["callers:P:1"].recall == pytest.approx(0.5)
    assert diff_by_id["callers:P:1"].f1 == pytest.approx(0.5)
    assert diff_by_id["callers:P:1"].missing == ["1500-INIT"]
    assert diff_by_id["callers:P:1"].hallucinated == ["9999-FAKE"]

    assert diff_by_id["dead_code:P:2"].f1 == 0.0
    assert diff_by_id["dead_code:P:2"].hallucinated == ["GHOST-PARA"]

    assert diff_by_id["complexity:P:3"].exact_match is False
    assert diff_by_id["record_layout:P:4"].precision == pytest.approx(1.0 / 3.0)
    assert diff_by_id["record_layout:P:4"].recall == pytest.approx(0.5)
    assert diff_by_id["record_layout:P:4"].hallucinated == ["extra"]
    assert diff_by_id["calls:P:5"].answered is False

    # Renderers
    as_dict = mixed.to_dict()
    assert as_dict["summary"]["unanswered_count"] == 1
    assert len(as_dict["by_category"]) == 5
    assert len(as_dict["diffs"]) == 5

    text_out = mixed.to_text()
    assert "lu bench eval -- scorecard" in text_out
    assert "Diffs (5 mismatch(es)):" in text_out
    assert "9999-FAKE" in text_out

    md_out = mixed.to_markdown()
    assert "# COBOL Reading Eval Scorecard" in md_out
    assert "## By Category" in md_out
    assert "## Item Diffs (5)" in md_out


def test_load_dataset_and_predictions_json_and_jsonl(tmp_path: Path) -> None:
    repo, cpy = _build_sample_repo(tmp_path / "repo")
    ds = generate_eval_dataset(repo, limit=4, copybook_paths=[cpy])

    json_file = tmp_path / "ds.json"
    json_file.write_text(ds.to_json(), encoding="utf-8")
    loaded_json = load_eval_dataset(json_file)
    assert [i.id for i in loaded_json.items] == [i.id for i in ds.items]

    jsonl_file = tmp_path / "ds.jsonl"
    jsonl_file.write_text(ds.to_jsonl(), encoding="utf-8")
    loaded_jsonl = load_eval_dataset(jsonl_file)
    assert [i.id for i in loaded_jsonl.items] == [i.id for i in ds.items]

    # Predictions as wrapped object, list, and JSONL
    wrapped = tmp_path / "pred_wrapped.json"
    wrapped.write_text(
        json.dumps(
            {
                "predictions": [
                    {"id": item.id, "answer": item.expected} for item in ds.items
                ]
            }
        ),
        encoding="utf-8",
    )
    assert (
        score_eval_predictions(ds, load_eval_predictions(wrapped)).exact_match_rate
        == 1.0
    )

    pred_jsonl = tmp_path / "pred.jsonl"
    pred_jsonl.write_text(
        "\n".join(
            json.dumps({"id": item.id, "predicted": item.expected}) for item in ds.items
        )
        + "\n",
        encoding="utf-8",
    )
    assert (
        score_eval_predictions(ds, load_eval_predictions(pred_jsonl)).exact_match_rate
        == 1.0
    )


def test_cli_bench_eval_generate_and_score_e2e(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, cpy = _build_sample_repo(tmp_path / "repo")

    assert lucille_main(["bench", "eval", "--help"]) == 0
    assert "usage: lu bench eval" in capsys.readouterr().out

    assert lucille_main(["bench", "eval"]) == 2
    assert "usage: lu bench eval" in capsys.readouterr().err

    ds_json = tmp_path / "out" / "dataset.json"
    code = lucille_main(
        [
            "bench",
            "eval",
            "generate",
            str(repo),
            "--copybook-path",
            str(cpy),
            "--limit",
            "6",
            "-o",
            str(ds_json),
        ]
    )
    assert code == 0
    assert capsys.readouterr().out == ""
    payload = json.loads(ds_json.read_text(encoding="utf-8"))
    assert payload["item_count"] == 6

    # JSONL to stdout
    code = lucille_main(
        [
            "bench",
            "eval",
            "generate",
            str(repo),
            "--format",
            "jsonl",
            "--category",
            "dead_code",
            "--category",
            "calls",
        ]
    )
    assert code == 0
    stdout_lines = [ln for ln in capsys.readouterr().out.split("\n") if ln.strip()]
    assert len(stdout_lines) == 4
    assert {json.loads(ln)["category"] for ln in stdout_lines} == {"dead_code", "calls"}

    # Build predictions file from generated JSON dataset and score in all 3 formats
    preds_path = tmp_path / "preds.json"
    preds_path.write_text(
        json.dumps({item["id"]: item["expected"] for item in payload["items"]}),
        encoding="utf-8",
    )

    assert lucille_main(["bench", "eval", "score", str(ds_json), str(preds_path)]) == 0
    assert "Exact match: 6/6 (100.0%)" in capsys.readouterr().out

    md_path = tmp_path / "scorecard.md"
    assert (
        lucille_main(
            [
                "bench",
                "eval",
                "score",
                str(ds_json),
                str(preds_path),
                "--format",
                "markdown",
                "-o",
                str(md_path),
            ]
        )
        == 0
    )
    assert "# COBOL Reading Eval Scorecard" in md_path.read_text(encoding="utf-8")

    assert (
        lucille_main(
            [
                "bench",
                "eval",
                "score",
                str(ds_json),
                str(preds_path),
                "--format",
                "json",
            ]
        )
        == 0
    )
    scored_json = json.loads(capsys.readouterr().out)
    assert scored_json["summary"]["exact_match_rate"] == 1.0


def test_cli_bench_eval_error_paths_and_existing_bench_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, _ = _build_sample_repo(tmp_path / "repo")
    out_dir = tmp_path / "existing-dir"
    out_dir.mkdir()

    # Non-directory repo
    assert lucille_main(["bench", "eval", "generate", str(tmp_path / "nope")]) == 2
    assert "is not a directory" in capsys.readouterr().err

    # Output path is a directory
    assert (
        lucille_main(["bench", "eval", "generate", str(repo), "-o", str(out_dir)]) == 2
    )
    assert "is a directory" in capsys.readouterr().err

    # Invalid category and limit
    assert (
        lucille_main(["bench", "eval", "generate", str(repo), "--category", "nope"])
        == 2
    )
    assert "unknown eval category" in capsys.readouterr().err
    assert lucille_main(["bench", "eval", "generate", str(repo), "--limit", "0"]) == 2
    assert "positive integer" in capsys.readouterr().err

    # Score missing files / malformed JSON
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json\n", encoding="utf-8")
    assert (
        lucille_main(["bench", "eval", "score", str(tmp_path / "x"), str(bad_json)])
        == 2
    )
    assert "is not a file" in capsys.readouterr().err
    assert (
        lucille_main(["bench", "eval", "score", str(bad_json), str(tmp_path / "x")])
        == 2
    )
    assert "is not a file" in capsys.readouterr().err
    assert lucille_main(["bench", "eval", "score", str(bad_json), str(bad_json)]) == 2
    assert "invalid JSON" in capsys.readouterr().err

    # Non-integer limit and score -o directory
    assert lucille_main(["bench", "eval", "generate", str(repo), "--limit", "abc"]) == 2
    assert "positive integer" in capsys.readouterr().err
    assert (
        lucille_main(
            ["bench", "eval", "score", str(bad_json), str(bad_json), "-o", str(out_dir)]
        )
        == 2
    )
    assert "is a directory" in capsys.readouterr().err

    # Existing `lu bench REPO` remains 100% unchanged
    assert (
        lucille_main(["bench", str(repo), "--quick", "--jobs", "1", "--no-progress"])
        == 0
    )
    assert "lu bench --" in capsys.readouterr().out


def test_edge_cases_empty_loaders_and_scoring_types(tmp_path: Path) -> None:
    empty_repo = tmp_path / "empty_repo"
    empty_repo.mkdir()
    empty_ds = generate_eval_dataset(empty_repo)
    assert empty_ds.items == []
    assert empty_ds.to_jsonl() == ""
    empty_score = score_eval_predictions(empty_ds, {})
    assert empty_score.total_items == 0
    assert empty_score.macro_f1 == 0.0
    assert "Items: 0" in empty_score.to_text()
    assert "| Total items | 0 |" in empty_score.to_markdown()

    # Program with no DATA DIVISION and no paragraphs (only leading STOP RUN)
    minimal_repo = tmp_path / "min_repo"
    minimal_repo.mkdir()
    (minimal_repo / "MINPROG.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. MINPROG.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    min_ds = generate_eval_dataset(minimal_repo, limit=100)
    assert min_ds.programs_analyzed == 1

    # Infer answer_kind from expected when omitted
    inferred_set = EvalItem.from_dict(
        {"id": "a", "category": "calls", "expected": ["X"]}
    )
    inferred_map = EvalItem.from_dict(
        {"id": "b", "category": "record_layout", "expected": {"byte_offset": 0}}
    )
    inferred_scalar = EvalItem.from_dict(
        {"id": "c", "category": "complexity", "expected": "LOW"}
    )
    assert inferred_set.answer_kind == ANSWER_SYMBOL_SET
    assert inferred_map.answer_kind == ANSWER_STRUCTURED
    assert inferred_scalar.answer_kind == ANSWER_EXACT_SCALAR

    # Empty files, blank JSONL lines, and malformed payloads
    empty_file = tmp_path / "empty.jsonl"
    empty_file.write_text("\n   \n", encoding="utf-8")
    assert load_eval_dataset(empty_file).items == []
    assert load_eval_predictions(empty_file) == {}

    blank_jsonl = tmp_path / "blank.jsonl"
    blank_jsonl.write_text(
        '\n{"id": "a", "category": "calls", "expected": ["X"]}\n\n',
        encoding="utf-8",
    )
    assert len(load_eval_dataset(blank_jsonl).items) == 1

    multi_blank_jsonl = tmp_path / "multi_blank.jsonl"
    multi_blank_jsonl.write_text(
        '\n{"id": "a", "category": "calls", "expected": ["X"]}\n\n'
        '{"id": "b", "category": "calls", "expected": ["Y"]}\n',
        encoding="utf-8",
    )
    assert len(load_eval_dataset(multi_blank_jsonl).items) == 2

    single_pred = tmp_path / "single_pred.jsonl"
    single_pred.write_text('{"id": "a", "answer": ["X"]}\n', encoding="utf-8")
    assert load_eval_predictions(single_pred) == {"a": ["X"]}

    scalar_json = tmp_path / "scalar.json"
    scalar_json.write_text("42\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported eval dataset"):
        load_eval_dataset(scalar_json)
    with pytest.raises(ValueError, match="predictions must be"):
        load_eval_predictions(scalar_json)

    with pytest.raises(ValueError, match="'items' field must be a list"):
        EvalDataset.from_dict({"items": "nope"})

    bad_pred_list = tmp_path / "bad_list.json"
    bad_pred_list.write_text(json.dumps([{"answer": 1}]), encoding="utf-8")
    with pytest.raises(ValueError, match="object with 'id'"):
        load_eval_predictions(bad_pred_list)

    # Prediction entry without answer key yields None -> unanswered
    no_val = tmp_path / "no_val.json"
    no_val.write_text(json.dumps([{"id": "c"}]), encoding="utf-8")
    assert load_eval_predictions(no_val) == {"c": None}

    # Scoring edge cases: scalar bool/non-numeric/string, structured missing/non-map,
    # symbol_set blank string & non-iterable wrong type
    edge_items = [
        EvalItem("s1", "P", "P.cbl", "complexity", "S1", "q", ANSWER_EXACT_SCALAR, 5),
        EvalItem(
            "s2", "P", "P.cbl", "complexity", "S2", "q", ANSWER_EXACT_SCALAR, "LOW"
        ),
        EvalItem(
            "s3", "P", "P.cbl", "complexity", "S3", "q", ANSWER_EXACT_SCALAR, True
        ),
        EvalItem("s4", "P", "P.cbl", "complexity", "S4", "q", ANSWER_EXACT_SCALAR, 3),
        EvalItem("s5", "P", "P.cbl", "complexity", "S5", "q", ANSWER_EXACT_SCALAR, 3),
        EvalItem(
            "m1",
            "P",
            "P.cbl",
            "record_layout",
            "M1",
            "q",
            ANSWER_STRUCTURED,
            {"byte_offset": 0, "byte_length": 4},
        ),
        EvalItem(
            "m2",
            "P",
            "P.cbl",
            "record_layout",
            "M2",
            "q",
            ANSWER_STRUCTURED,
            {"byte_offset": 0, "byte_length": 4},
        ),
        EvalItem(
            "m3",
            "P",
            "P.cbl",
            "record_layout",
            "M3",
            "q",
            ANSWER_STRUCTURED,
            {"byte_offset": 0, "byte_length": 4},
        ),
        EvalItem("u1", "P", "P.cbl", "calls", "U1", "q", ANSWER_SYMBOL_SET, []),
        EvalItem("u2", "P", "P.cbl", "calls", "U2", "q", ANSWER_SYMBOL_SET, ["A"]),
    ]
    rep = score_eval_predictions(
        edge_items,
        {
            "s1": "not-a-number",
            "s2": "low",
            "s3": 1,  # bool vs int must NOT match
            "s4": None,  # unanswered scalar
            "s5": [3],  # non-scalar wrong type
            "m1": None,  # unanswered structured
            "m2": "not-a-dict",  # wrong type structured
            "m3": {"byte_offset": 0},  # missing key
            "u1": "   ",  # blank string -> empty set -> exact match
            "u2": 123,  # non-string/non-list wrong type
        },
    )
    by_id = {d.id: d for d in rep.items}
    assert by_id["s1"].exact_match is False
    assert by_id["s2"].exact_match is True
    assert by_id["s3"].exact_match is False
    assert by_id["s4"].answered is False
    assert by_id["s5"].exact_match is False
    assert by_id["m1"].answered is False
    assert by_id["m2"].exact_match is False
    assert by_id["m3"].missing == ["byte_length"]
    assert by_id["u1"].exact_match is True
    assert by_id["u2"].exact_match is False
    assert by_id["u2"].hallucinated == ["123"]


def test_record_layout_duplicate_filler_children_have_unique_ids_and_oracle_100(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "dup_repo"
    repo.mkdir()
    (repo / "TEST1.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. TEST1.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-REC.\n"
        "           05  WS-HEAD           PIC X(4).\n"
        "           05  FILLER.\n"
        "               10  SUB-X         PIC X(2).\n"
        "           05  FILLER.\n"
        "               10  SUB-X         PIC X(4).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-PARA.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    ds = generate_eval_dataset(repo, categories=["record_layout"])
    ids = [item.id for item in ds.items]
    assert len(ids) == len(set(ids))
    assert not any(item.subject.endswith("SUB-X") for item in ds.items)
    assert any(item.subject == "WS-REC" and item.expected == 10 for item in ds.items)
    assert any(item.subject == "WS-REC.WS-HEAD" for item in ds.items)

    oracle = {item.id: item.expected for item in ds.items}
    scored = score_eval_predictions(ds, oracle)
    assert scored.exact_match_rate == 1.0


def test_cross_program_callers_attach_dynamic_call_and_parse_caveats(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "dyn_repo"
    repo.mkdir()
    (repo / "PROGA.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROGA.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-TARGET PIC X(8).\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-A.\n"
        "           CALL WS-TARGET.\n"
        "           CALL 'PROGB'.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    (repo / "PROGB.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. PROGB.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-B.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    ds = generate_eval_dataset(repo, categories=["callers"])
    prog_b_items = [item for item in ds.items if item.subject == "PROGRAM:PROGB"]
    assert len(prog_b_items) == 1
    assert prog_b_items[0].expected == ["PROGA"]
    assert any(
        "dynamic CALL" in c and "PROGA.cbl" in c for c in prog_b_items[0].caveats
    )


def test_single_line_jsonl_prediction_with_more_than_five_keys(tmp_path: Path) -> None:
    pred_answer = tmp_path / "one_answer.jsonl"
    pred_answer.write_text(
        json.dumps(
            {
                "id": "calls:PAYMAIN:12345678",
                "program": "PAYMAIN",
                "category": "calls",
                "subject": "PAYMAIN",
                "question": "Which programs?",
                "model": "test-model",
                "latency_ms": 12,
                "expected": ["WRONG"],
                "answer": ["PAYSUB"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    assert load_eval_predictions(pred_answer) == {"calls:PAYMAIN:12345678": ["PAYSUB"]}

    pred_expected = tmp_path / "one_expected.jsonl"
    pred_expected.write_text(
        json.dumps(
            {
                "id": "calls:PAYMAIN:12345678",
                "program": "PAYMAIN",
                "source_file": "src/PAYMAIN.cbl",
                "category": "calls",
                "subject": "PAYMAIN",
                "question": "Which programs?",
                "expected": ["PAYSUB"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    assert load_eval_predictions(pred_expected) == {
        "calls:PAYMAIN:12345678": ["PAYSUB"]
    }


def test_bench_help_documents_eval_and_existing_eval_dir_benchmarks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert lucille_main(["bench", "--help"]) == 0
    help_text = capsys.readouterr().out
    assert "eval {generate,score}" in help_text
    assert "./eval" in help_text

    # Create a local ./eval directory with a COBOL program.
    eval_dir, _ = _build_sample_repo(tmp_path / "eval")
    monkeypatch.chdir(tmp_path)

    # `lu bench eval --quick` benchmarks the existing ./eval directory.
    assert (
        lucille_main(["bench", "eval", "--quick", "--jobs", "1", "--no-progress"]) == 0
    )
    assert "lu bench --" in capsys.readouterr().out

    # Explicit eval subcommands and help still route to `eval_main`.
    assert lucille_main(["bench", "eval", "--help"]) == 0
    assert "usage: lu bench eval" in capsys.readouterr().out

    assert (
        lucille_main(
            [
                "bench",
                "eval",
                "generate",
                str(eval_dir),
                "--category",
                "calls",
            ]
        )
        == 0
    )
    generated = json.loads(capsys.readouterr().out)
    assert generated["categories"] == ["calls"]


def test_eval_corpus_wave3_regressions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from lucille.workspace.bench import eval_cli

    # 1. Malformed dataset JSON (non-dict items, null ints, bad caveats) -> ValueError / exit 2
    bad_ds = tmp_path / "bad_ds.json"
    bad_ds.write_text('{"items": [123]}', encoding="utf-8")
    pred_ok = tmp_path / "pred_ok.json"
    pred_ok.write_text('{"id1": 1}', encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        load_eval_dataset(bad_ds)
    assert eval_cli.main(["score", str(bad_ds), str(pred_ok)]) == 2
    assert "Traceback" not in capsys.readouterr().err

    with pytest.raises(ValueError, match="integer"):
        EvalDataset.from_dict({"items": [], "programs_analyzed": True})
    with pytest.raises(ValueError, match="list"):
        EvalDataset.from_dict({"items": [], "caveats": "not-a-list"})
    assert (
        EvalDataset.from_dict(
            {"items": [], "programs_analyzed": None}
        ).programs_analyzed
        == 0
    )

    # 2. Duplicate PROGRAM-ID across two files resolves callees per file
    dup_repo = tmp_path / "dup_repo"
    dup_repo.mkdir()
    (dup_repo / "clean_callee.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLEE.\n"
        "       PROCEDURE DIVISION.\n"
        "       MAIN-P.\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    (dup_repo / "calling_callee.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. CALLEE.\n"
        "       PROCEDURE DIVISION.\n"
        "       ALT-P.\n"
        "           CALL 'THIRD'\n"
        "           GOBACK.\n",
        encoding="utf-8",
    )
    dup_ds = generate_eval_dataset(dup_repo, categories=["calls"])
    by_file = {it.source_file: it.expected for it in dup_ds.items}
    assert by_file == {"clean_callee.cbl": [], "calling_callee.cbl": ["THIRD"]}

    # 3. Single-line JSONL unanswered prediction {"id": "..."}
    one_line = tmp_path / "one_line.jsonl"
    one_line.write_text('{"id": "dead_code:P:1"}\n', encoding="utf-8")
    assert load_eval_predictions(one_line) == {"dead_code:P:1": None}

    # 4. Wrapper object with 4+ metadata keys unwraps "predictions"
    wrapped_four = tmp_path / "wrapped4.json"
    wrapped_four.write_text(
        json.dumps(
            {
                "model": "m",
                "run_id": "1",
                "timestamp": "2026-12-27T00:00:00Z",
                "predictions": {"dead_code:P:1": ["DEAD-P"]},
            }
        ),
        encoding="utf-8",
    )
    assert load_eval_predictions(wrapped_four) == {"dead_code:P:1": ["DEAD-P"]}

    # 5. Symlink escaping repo_dir is skipped by generate_eval_dataset
    outside = tmp_path / "secret.cbl"
    outside.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SECRET.\n"
        "       PROCEDURE DIVISION.\n"
        "           STOP RUN.\n",
        encoding="utf-8",
    )
    sym_repo = tmp_path / "sym_repo"
    sym_repo.mkdir()
    (sym_repo / "escape.cbl").symlink_to(outside)
    sym_ds = generate_eval_dataset(sym_repo)
    assert sym_ds.programs_analyzed == 0
    assert sym_ds.items == []
