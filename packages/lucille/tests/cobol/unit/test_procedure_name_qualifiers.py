"""A procedure name qualified by its section (`X OF S`, `X IN S`) in a
computed GO TO, a SORT / MERGE INPUT / OUTPUT PROCEDURE and an XML PARSE
PROCESSING PROCEDURE: the qualifier is recorded in the statement's metadata,
the way PERFORM and GO TO record `target_qualifier`, and the names after it
are not lost."""

from tests.cobol._builders import FAIL_FAST, parse, program


def _statement(body: str, type_name: str):
    result = parse(
        program(
            working_storage="       01 WS-V PIC 9.\n       01 WS-DOC PIC X(10).\n",
            procedure=f"       M0.\n{body}\n       X1.\n           EXIT.\n",
        ),
        recovery=FAIL_FAST,
    )
    assert result.success, result.errors
    return next(iter(result.ast.find_all_by_type(type_name)))


def test_computed_go_to_keeps_every_qualified_target():
    go = _statement(
        "           GO TO A1 OF S1, B1 C1 IN S3 DEPENDING ON WS-V.", "GoStatement"
    )
    assert go.target_paragraphs == ["A1", "B1", "C1"]
    assert go.metadata["target_qualifiers"] == ["S1", None, "S3"]
    assert go.depending_on_variable == "WS-V"


def test_computed_go_to_without_qualifiers_records_none():
    go = _statement("           GO TO A1 B1 DEPENDING ON WS-V.", "GoStatement")
    assert go.target_paragraphs == ["A1", "B1"]
    assert "target_qualifiers" not in go.metadata


def test_sort_procedures_record_their_qualifiers():
    sort = _statement(
        "           SORT SF ON ASCENDING KEY SK\n"
        "               INPUT PROCEDURE IS A1 OF S1 THRU A9 IN S1\n"
        "               OUTPUT PROCEDURE B1.",
        "SortStatement",
    )
    assert (sort.input_procedure, sort.input_procedure_thru) == ("A1", "A9")
    assert sort.output_procedure == "B1"
    assert sort.metadata["input_qualifier"] == "S1"
    assert sort.metadata["input_thru_qualifier"] == "S1"
    assert "output_qualifier" not in sort.metadata


def test_merge_output_procedure_records_its_qualifier():
    merge = _statement(
        "           MERGE SF ON ASCENDING KEY SK USING F1 F2\n"
        "               OUTPUT PROCEDURE B1 IN S2.",
        "MergeStatement",
    )
    assert merge.output_procedure == "B1"
    assert merge.metadata["output_qualifier"] == "S2"


def test_xml_parse_processing_procedure_records_its_qualifier():
    xml = _statement(
        "           XML PARSE WS-DOC PROCESSING PROCEDURE A1 OF S1\n"
        "               THRU A9 OF S1\n"
        "           END-XML.",
        "XmlJsonStatement",
    )
    assert (xml.processing_procedure, xml.processing_procedure_thru) == ("A1", "A9")
    assert xml.metadata["processing_qualifier"] == "S1"
    assert xml.metadata["processing_thru_qualifier"] == "S1"
