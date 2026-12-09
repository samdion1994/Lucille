"""architecture.json, descriptions and the describe worksheets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lucille.workspace.floorplan.architecture import (
    ArchitectureError,
    assign_files,
    compile_glob,
    load_architecture,
    load_descriptions,
    parse_architecture,
)
from lucille.workspace.floorplan.cli import main
from lucille.workspace.floorplan.describe import header_comments


def _arch(**extra: object) -> dict[str, object]:
    return {
        "project": {"name": "Shop", "summary": "Orders."},
        "nodes": [
            {
                "id": "orders",
                "label": "Orders",
                "kind": "service",
                "paths": ["cbl", "jcl/ORD*"],
            },
            {
                "id": "orders.calc",
                "parent": "orders",
                "label": "Pricing",
                "kind": "feature",
                "paths": ["cbl/ORDCALC.cbl"],
            },
            {
                "id": "layouts",
                "label": "Layouts",
                "kind": "library",
                "paths": ["cpy/**/*.cpy", "cpy/*.cpy"],
                "exclude": ["cpy/OLD*"],
            },
        ],
        **extra,
    }


@pytest.mark.parametrize(
    ("pattern", "path", "hit"),
    [
        ("cbl", "cbl/A.cbl", True),
        ("cbl", "cblx/A.cbl", False),
        ("**/*.cpy", "a/b/C.cpy", True),
        ("**/*.cpy", "C.cpy", True),
        ("*.cpy", "a/C.cpy", False),
        ("src/{A,B}?.cbl", "src/B1.cbl", True),
        ("cbl/PAY[12]*", "cbl/PAY1X.cbl", True),
        ("cbl/PAY[12]*", "cbl/PAY3X.cbl", False),
        ("cbl/PAY[!12]*", "cbl/PAY3X.cbl", True),
        ("cbl/[A-C]*", "cbl/BX.cbl", True),
        ("cbl/[A-C]", "cbl/B/x.cbl", False),
        ("a[]]b", "a]b", True),
        ("a[/]b", "a/b", False),
    ],
)
def test_globs(pattern: str, path: str, hit: bool) -> None:
    assert bool(compile_glob(pattern).regex.match(path)) is hit


@pytest.mark.parametrize("bad", ["", "a{b", "a[b", "x" * 301])
def test_bad_globs(bad: str) -> None:
    with pytest.raises(ValueError):
        compile_glob(bad)


def test_deepest_node_wins_and_excludes_inherit() -> None:
    arch = parse_architecture(_arch())
    owner, warnings = assign_files(
        arch, ["cbl/ORDMAIN.cbl", "cbl/ORDCALC.cbl", "cpy/ORDREC.cpy", "cpy/OLDREC.cpy"]
    )
    assert owner == {
        "cbl/ORDMAIN.cbl": "orders",
        "cbl/ORDCALC.cbl": "orders.calc",
        "cpy/ORDREC.cpy": "layouts",
        "cpy/OLDREC.cpy": "unassigned",
    }
    assert warnings == ['node "orders" path "jcl/ORD*" matches no file']


def test_sibling_ties_warn() -> None:
    raw = _arch()
    raw["nodes"].append(
        {"id": "twin", "label": "Twin", "kind": "service", "paths": ["cbl"]}
    )  # type: ignore[attr-defined]
    owner, warnings = assign_files(parse_architecture(raw), ["cbl/A.cbl"])
    assert owner["cbl/A.cbl"] == "orders"
    assert "matched two sibling nodes" in warnings[-1]


def test_every_problem_is_reported() -> None:
    raw = {
        "project": {},
        "audience": "nobody",
        "nodes": [
            {"id": "a b", "kind": "service"},
            {
                "id": "x",
                "kind": "planet",
                "parent": "missing",
                "paths": ["a{"],
                "label": 3,
            },
            {"id": "x", "kind": "ui", "parent": 4, "tags": "t"},
            "nope",
            {"id": "c1", "kind": "ui", "parent": "c2"},
            {"id": "c2", "kind": "ui", "parent": "c1"},
        ],
        "edges": [{"from": "x", "to": "x", "kind": "teleport", "label": ""}, 5],
        "flows": [{"id": "f", "steps": [{"node": "x", "note": ""}]}, {"title": "t"}],
        "tour": "no",
    }
    with pytest.raises(ArchitectureError) as err:
        parse_architecture(raw)
    text = str(err.value)
    for expected in (
        "project must be",
        "audience must be",
        "nodes[0].id",
        'nodes[1] ("x").kind',
        "paths[0]",
        ".label must be a string",
        ".parent must be a node id",
        "used twice",
        'parent "missing"',
        "nodes[3] must be an object",
        "its own ancestor",
        "edges[0].kind",
        "edges[1] must be",
        "at least 2 steps",
        "flows[1] needs an id",
        "tour must be a list",
    ):
        assert expected in text, expected
    with pytest.raises(ArchitectureError, match="JSON object"):
        parse_architecture([])
    with pytest.raises(ArchitectureError, match="nodes must be"):
        parse_architecture({"project": {"name": "x"}})
    with pytest.raises(ArchitectureError, match="flows must be a list"):
        parse_architecture({**_arch(), "flows": {}})


def test_load_files(tmp_path: Path) -> None:
    assert load_architecture(tmp_path) is None
    (tmp_path / "architecture.json").write_text("{nope")
    with pytest.raises(ArchitectureError, match="not valid JSON"):
        load_architecture(tmp_path)
    (tmp_path / "descriptions").mkdir()
    (tmp_path / "descriptions" / "a.json").write_text(
        json.dumps(
            {
                "files": {
                    "x": {"name": "X", "d": "Does x."},
                    "y": {"name": "", "d": ""},
                },
                "routes": {"TRAN A": {"d": "Starts."}},
            }
        )
    )
    found = load_descriptions(tmp_path)
    assert found.files == {"x": {"name": "X", "d": "Does x."}}
    assert found.routes == {"TRAN A": {"name": "", "d": "Starts."}}
    (tmp_path / "descriptions" / "b.json").write_text(
        json.dumps({"files": {"x": 1}, "routes": []})
    )
    (tmp_path / "descriptions" / "c.json").write_text("[]")
    with pytest.raises(ArchitectureError) as err:
        load_descriptions(tmp_path)
    assert 'b.json files["x"]' in str(err.value)
    assert "b.json routes must be an object" in str(err.value)
    assert "c.json must be a JSON object" in str(err.value)


def test_header_comments() -> None:
    text = (
        "      * PROGRAM TO PRICE ORDERS\n"
        "      *----------------\n"
        "       IDENTIFICATION DIVISION.\n"
        "//* NIGHTLY JOB\n"
        "/* PL/I NOTE */\n"
    )
    assert header_comments(text) == [
        "PROGRAM TO PRICE ORDERS",
        "NIGHTLY JOB",
        "PL/I NOTE",
    ]
    assert len(header_comments("      * x\n" * 50)) == 10


def test_named_map_end_to_end(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    out = repo / ".lucille" / "floorplan"
    out.mkdir(parents=True)
    arch = _arch(
        audience="developers",
        edges=[{"from": "layouts", "to": "ext.missing", "kind": "data", "label": "x"}],
        flows=[
            {
                "id": "o",
                "title": "Order",
                "steps": [
                    {"node": "TRAN ORD1", "note": "starts"},
                    {"node": "orders.calc", "note": "prices"},
                ],
            }
        ],
        tour=[{"node": "cbl/ORDMAIN.cbl", "title": "Main", "note": "start here"}],
    )
    (out / "architecture.json").write_text(json.dumps(arch))
    assert main(["describe", str(repo), "--no-progress"]) == 0
    said = capsys.readouterr().out
    assert "to describe: 6 files and 1 transactions" in said
    sheet = (out / ".cache" / "worksheets" / "orders.md").read_text()
    assert (
        "### cbl/ORDMAIN.cbl" in sheet
        and "Calls: ORDCALC, NOWHERE (not in the repository)" in sheet
    )
    assert "jcl/ORDJOB.jcl (STEP010)" in sheet
    assert "### TRAN ORD1" in sheet
    skeleton = out / "descriptions" / "orders.json"
    data = json.loads(skeleton.read_text())
    data["files"]["cbl/ORDMAIN.cbl"] = {"name": "Order entry", "d": "Takes an order."}
    data["routes"]["TRAN ORD1"] = {"name": "Order screen", "d": "Opens order entry."}
    skeleton.write_text(json.dumps(data))
    assert main(["describe", str(repo), "--no-progress"]) == 0
    assert "to describe: 5 files and 0 transactions" in capsys.readouterr().out
    assert main(["build", str(repo), "--no-progress"]) == 0
    said = capsys.readouterr().out
    assert "descriptions: files 1/6, transactions 1/1" in said
    assert "warning: " in said and "unassigned" in said
    graph = json.loads((out / "graph.json").read_text())
    files = {f["p"]: f for f in graph["files"]}
    assert (
        files["cbl/ORDMAIN.cbl"]["name"] == "Order entry"
        and "auto" not in files["cbl/ORDMAIN.cbl"]
    )
    assert files["cbl/ORDCALC.cbl"]["n"] == "orders.calc"
    assert (
        graph["project"]["name"] == "Shop" and graph["meta"]["audience"] == "developers"
    )
    assert graph["flows"][0]["steps"][0]["ref"] == "r:0"
    assert graph["tour"] == [
        {"ref": "f:cbl/ORDMAIN.cbl", "title": "Main", "note": "start here"}
    ]
    assert {
        "a": "n:layouts",
        "b": "n:ext.missing",
        "k": "data",
        "w": 1,
        "labels": ["x"],
    } in graph["links"]
    assert graph["meta"]["counts"]["unassigned"] == 2


def test_every_member_described(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    assert main(["describe", str(repo), "--no-progress"]) == 0
    out = repo / ".lucille" / "floorplan" / "descriptions"
    for path in out.glob("*.json"):
        data = json.loads(path.read_text())
        for section in data.values():
            for entry in section.values():
                entry.update(name="N", d="D.")
        path.write_text(json.dumps(data))
    capsys.readouterr()
    assert main(["describe", str(repo), "--no-progress"]) == 0
    assert "every file and transaction is described" in capsys.readouterr().out


def test_bad_references_stop_the_build(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # noqa: F811
    out = repo / ".lucille" / "floorplan"
    out.mkdir(parents=True)
    arch = _arch(
        edges=[{"from": "nowhere", "to": "orders", "kind": "call", "label": ""}],
        flows=[
            {
                "id": "o",
                "title": "O",
                "steps": [
                    {"node": "orders", "note": ""},
                    {"node": "ghost.cbl", "note": ""},
                ],
            }
        ],
        tour=[{"node": "TRAN NOPE", "title": "", "note": ""}],
    )
    (out / "architecture.json").write_text(json.dumps(arch))
    assert main(["build", str(repo), "--no-progress"]) == 2
    err = capsys.readouterr().err
    assert "invalid map files" in err
    assert 'edges[0].from: "nowhere"' in err
    assert 'flows[0].steps[1]: "ghost.cbl"' in err
    assert 'tour[0]: "TRAN NOPE"' in err


def test_reserved_ids_and_a_byte_order_mark(tmp_path: Path) -> None:
    for reserved in ("unassigned", "ext.db2"):
        arch = _arch()
        arch["nodes"].append({"id": reserved, "label": "X", "kind": "service"})  # type: ignore[attr-defined]
        with pytest.raises(ArchitectureError, match="lucille' own"):
            parse_architecture(arch)
    (tmp_path / "architecture.json").write_text(json.dumps(_arch()), "utf-8-sig")
    assert load_architecture(tmp_path) is not None
    (tmp_path / "descriptions").mkdir()
    (tmp_path / "descriptions" / "a.json").write_text(
        json.dumps({"files": {"a.cbl": {"name": "A", "d": "Does A."}}}), "utf-8-sig"
    )
    assert load_descriptions(tmp_path).files["a.cbl"]["d"] == "Does A."
