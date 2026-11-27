"""In-stream data: DD * / DD DATA, DLM= and the records they hold."""

import pytest

from lucille.jcl import JCLSyntaxError, explode_job, parse_jcl, validate_jcl
from lucille.jcl.model import ConditionalBlock, Step
from lucille.jcl.program_profiles import analyze_step
from lucille.jcl.sql_detector import detect_sql_in_job
from lucille.jcl.utils import control_card_text, instream_delimiter


@pytest.mark.unit
class TestInlineDataOrdering:
    """Fix 1: DD * inline data must not be merged with surrounding statements."""

    def test_statement_after_inline_data_is_parsed(self):
        jcl = (
            "//JOB1     JOB CLASS=A\n"
            "//STEP1    EXEC PGM=SORT\n"
            "//SYSIN    DD   *\n"
            "  SORT FIELDS=(1,10,CH,A)\n"
            "  RECORD TYPE=F\n"
            "/*\n"
            "//SYSOUT   DD   SYSOUT=*\n"
        )
        job = parse_jcl(jcl)
        dd_names = [dd.name for dd in job.steps[0].dd_statements]
        assert "SYSIN" in dd_names
        assert "SYSOUT" in dd_names

    def test_multiple_inline_data_blocks_interleaved(self):
        """5 DD * blocks — all steps must be parsed correctly."""
        jcl = "//DDJOB    JOB CLASS=A\n" + "".join(
            f"//STEP{i:02d}   EXEC PGM=IEFBR14\n"
            f"//DD{i:02d}     DD   *\n"
            f"DATA LINE {i}\n"
            "/*\n"
            for i in range(1, 6)
        )
        job = parse_jcl(jcl)
        assert len(job.steps) == 5
        for i, step in enumerate(job.steps, 1):
            assert len(step.dd_statements) == 1
            assert step.dd_statements[0].name == f"DD{i:02d}"

    def test_custom_delimiter_inline_data(self):
        jcl = (
            "//JOB1     JOB CLASS=A\n"
            "//STEP1    EXEC PGM=SORT\n"
            "//SYSIN    DD   DATA,DLM=@@\n"
            "  SORT FIELDS=(1,10,CH,A)\n"
            "@@\n"
            "//SYSOUT   DD   SYSOUT=*\n"
        )
        job = parse_jcl(jcl)
        dd_names = [dd.name for dd in job.steps[0].dd_statements]
        assert "SYSOUT" in dd_names


def _step_names(jcl: str) -> list[str]:
    return [s.name for s in parse_jcl(jcl).steps]


@pytest.mark.unit
class TestDlmOnlyMeansSomethingOnInstreamDds:
    def test_dlm_inside_quoted_path_does_not_swallow_job(self) -> None:
        jcl = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            "//DD1 DD PATH='/u/app/DLM=1/in',PATHDISP=KEEP\n"
            "//S2 EXEC PGM=B\n"
            "//DD2 DD DSN=X.Y,DISP=SHR\n"
        )
        assert _step_names(jcl) == ["S1", "S2"]
        assert parse_jcl(jcl).steps[1].dd_statements[0].name == "DD2"

    def test_dlm_on_dataset_dd_is_ignored(self) -> None:
        jcl = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            "//DD1 DD DSN=A.B,DISP=SHR,DLM=$$\n"
            "//S2 EXEC PGM=B\n"
        )
        assert _step_names(jcl) == ["S1", "S2"]

    def test_dlm_inside_quoted_dsn_on_continued_dd(self) -> None:
        jcl = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            "//DD1 DD DISP=SHR,\n"
            "//   PATH='/u/DLM=$$'\n"
            "//S2 EXEC PGM=B\n"
        )
        assert _step_names(jcl) == ["S1", "S2"]

    @pytest.mark.parametrize(
        "dd, delimiter",
        [
            ("//SYSIN DD *,DLM=$$", "$$"),
            ("//SYSIN DD DATA,DLM=$$", "$$"),
            ("//SYSIN DD *,DLM='@@'", "@@"),
        ],
    )
    def test_real_dlm_still_delimits(self, dd: str, delimiter: str) -> None:
        jcl = (
            "//J JOB\n"
            "//S1 EXEC PGM=A\n"
            f"{dd}\n"
            "DATA LINE\n"
            "//NOT A STATEMENT\n"
            f"{delimiter}\n"
            "//S2 EXEC PGM=B\n"
        )
        job = parse_jcl(jcl)
        assert [s.name for s in job.steps] == ["S1", "S2"]
        sysin = job.steps[0].dd_statements[0]
        assert "DATA LINE" in sysin.inline_data
        assert "//NOT A STATEMENT" in sysin.inline_data


@pytest.mark.unit
class TestInstreamDelimiterRule:
    @pytest.mark.parametrize(
        "params, expected",
        [
            ({"*": True}, ("/*", True)),
            ({"_pos_0": "*", "DLM": "$$"}, ("$$", False)),
            ({"DATA": True}, ("/*", False)),
            ({"DATA": True, "DLM": "'@@'"}, ("@@", False)),
            ({"DSN": "A.B", "DLM": "$$"}, None),
            ({"PATH": "/u/DLM=1"}, None),
        ],
    )
    def test_rule(self, params: dict, expected: tuple | None) -> None:
        assert instream_delimiter(params) == expected


@pytest.mark.unit
class TestQuotedDelimiter:
    """C4: ``DLM='$)'`` must not swallow the rest of the job."""

    def test_rest_of_job_parsed(self):
        jcl = (
            "//J        JOB (A),'B'\n"
            "//S1       EXEC PGM=IEBGENER\n"
            "//SYSUT1   DD *,DLM='$)'\n"
            "DATA1\n"
            "$)\n"
            "//SYSUT2   DD DSN=A.B,DISP=SHR\n"
            "//S2       EXEC PGM=IEFBR14\n"
        )
        job = parse_jcl(jcl)
        assert [s.name for s in job.steps] == ["S1", "S2"]
        assert [d.name for d in job.steps[0].dd_statements] == ["SYSUT1", "SYSUT2"]
        assert job.steps[0].dd_statements[0].inline_data == "DATA1"


@pytest.mark.unit
class TestIndentedDelimiterIsData:
    """C5: only a delimiter in columns 1-2 ends in-stream data."""

    def test_indented_comment_is_data(self):
        jcl = (
            "//J        JOB (A),'B'\n"
            "//S1       EXEC PGM=IKJEFT01\n"
            "//SYSTSIN  DD *\n"
            "  /* comment */\n"
            "  RUN PROG\n"
            "/*\n"
            "//S2       EXEC PGM=IEFBR14\n"
        )
        job = parse_jcl(jcl)
        s1 = job.steps[0]
        assert [d.name for d in s1.dd_statements] == ["SYSTSIN"]
        assert s1.dd_statements[0].inline_data == "  /* comment */\n  RUN PROG"
        assert [s.name for s in job.steps] == ["S1", "S2"]

    def test_indented_custom_delimiter_is_data(self):
        jcl = (
            "//J        JOB (A),'B'\n"
            "//S1       EXEC PGM=IEBGENER\n"
            "//SYSUT1   DD DATA,DLM=$$\n"
            "  $$X\n"
            "$$\n"
            "//S2       EXEC PGM=IEFBR14\n"
        )
        job = parse_jcl(jcl)
        assert job.steps[0].dd_statements[0].inline_data == "  $$X"
        assert [s.name for s in job.steps] == ["S1", "S2"]


@pytest.mark.unit
class TestNonStringDelimiter:
    """M3: ``DLM=(AB)`` is a syntax error, not an AttributeError."""

    def test_list_dlm_raises_syntax_error(self):
        jcl = (
            "//J        JOB (A),'B'\n"
            "//S1       EXEC PGM=X\n"
            "//IN       DD *,DLM=(AB)\n"
            "DATA\n"
            "AB\n"
        )
        with pytest.raises(JCLSyntaxError, match="DLM="):
            parse_jcl(jcl)


_JOB = "//J JOB (A),'X'\n"

# ---------------------------------------------------------------------------
# 7. An empty in-stream DD as the last statement
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestEmptyInstreamAtEnd:
    def test_dd_star_at_end_of_file_is_empty_instream_data(self) -> None:
        job = parse_jcl(_JOB + "//S EXEC PGM=X\n//IN DD *\n")
        assert job.steps[0].dd_statements[0].inline_data == ""

    def test_dd_star_at_end_of_file_validates_clean(self) -> None:
        assert validate_jcl(_JOB + "//S EXEC PGM=X\n//IN DD *\n") == []


# ─────────────────────────────────────────────────────────────────────────────
# Quoted DLM delimiter in inline data (parser.py:284-287)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.unit
class TestQuotedDLMDelimiter:
    """Test inline data with quoted DLM parameter."""

    def test_quoted_dlm_delimiter(self):
        jcl = (
            "//MYJOB  JOB (ACCT),'DESC'\n"
            "//STEP1  EXEC PGM=SORT\n"
            "//SYSIN  DD *,DLM='ZZ'\n"
            "  SORT FIELDS=COPY\n"
            "  GIVE OUTPUT\n"
            "ZZ\n"
            "//SYSOUT DD SYSOUT=*\n"
        )
        job = parse_jcl(jcl)
        sysin = job.steps[0].get_dd("SYSIN")
        assert sysin is not None
        assert sysin.inline_data is not None
        assert "SORT FIELDS=COPY" in sysin.inline_data
        assert "GIVE OUTPUT" in sysin.inline_data

    def test_unquoted_dlm_delimiter(self):
        jcl = (
            "//MYJOB  JOB (ACCT),'DESC'\n"
            "//STEP1  EXEC PGM=SORT\n"
            "//SYSIN  DD *,DLM=XX\n"
            "  SORT FIELDS=COPY\n"
            "XX\n"
            "//SYSOUT DD SYSOUT=*\n"
        )
        job = parse_jcl(jcl)
        sysin = job.steps[0].get_dd("SYSIN")
        assert sysin is not None
        assert sysin.inline_data is not None
        assert "SORT FIELDS=COPY" in sysin.inline_data


# Regression tests for issue #115.
#
# In-stream data records were normalized like JCL statements: columns 72-80
# were dropped from 80-column card images and tabs were expanded.  Data now
# reaches the DD as coded: an 80-column card image whole, any other record
# with its trailing blanks trimmed.  The program profiles and SQL detection,
# which read control statements, see columns 1-71 of a card image only, and
# an editor line of 72-79 characters whole.


def _card(text: str) -> str:
    return text.ljust(80)


def _numbered(text: str, seq: int) -> str:
    return text.ljust(72) + f"{seq:08d}"


def _job(*data: str, program: str = "IEBGENER", dd: str = "SYSUT1") -> str:
    return "\n".join(
        [
            _card("//J1 JOB (A),'X',CLASS=A"),
            _card(f"//S1 EXEC PGM={program}"),
            _card(f"//{dd} DD *"),
            *data,
            _card("/*"),
        ]
    )


@pytest.mark.unit
def test_columns_72_to_80_and_tabs_are_kept_issue_115():
    jcl = _job(
        "CUST0001 SMITH JOHN".ljust(71) + "X12345678",
        "RECORD2" + " " * 63 + " Z",
        "A\tB",
    )
    data = parse_jcl(jcl).steps[0].dd_statements[0].inline_data
    assert data == "\n".join(
        [
            "CUST0001 SMITH JOHN".ljust(71) + "X12345678",
            "RECORD2" + " " * 63 + " Z",
            "A\tB",
        ]
    )


@pytest.mark.unit
def test_card_image_kept_whole_other_records_trimmed_issue_115():
    jcl = _job(_card("DATA1"), "DATA2   ")
    data = parse_jcl(jcl).steps[0].dd_statements[0].inline_data
    assert data == _card("DATA1") + "\nDATA2"


@pytest.mark.unit
def test_editor_control_line_of_72_to_79_columns_read_whole_issue_115():
    # Not a card image: no sequence field to drop (review of PR #137).
    name = "PROD.VERY.LONG.DATASET.NAME.THAT.GOES.PAST.COLUMN.SEVENTY.ONE.TOO"
    line = f"  DELETE {name}"
    assert 71 < len(line) < 80
    jcl = _job(line, program="IDCAMS", dd="SYSIN")
    analysis = analyze_step(parse_jcl(jcl).steps[0])
    assert analysis is not None
    assert analysis.notes == [f"IDCAMS DELETE {name}"]


@pytest.mark.unit
def test_dd_data_and_dlm_keep_columns_too_issue_115():
    jcl = "\n".join(
        [
            _card("//J1 JOB (A),'X'"),
            _card("//S1 EXEC PGM=X"),
            _card("//IN DD DATA,DLM=$$"),
            "//NOT JCL".ljust(72) + "00000100",
            _card("$$"),
        ]
    )
    data = parse_jcl(jcl).steps[0].dd_statements[0].inline_data
    assert data == "//NOT JCL".ljust(72) + "00000100"


@pytest.mark.unit
def test_delimiter_with_sequence_number_still_ends_data_issue_115():
    jcl = "\n".join(
        [
            _card("//J1 JOB (A),'X'"),
            _card("//S1 EXEC PGM=X"),
            _card("//IN DD *"),
            _numbered("REC1", 10),
            _numbered("/*", 20),
            _card("//S2 EXEC PGM=Y"),
        ]
    )
    job = parse_jcl(jcl)
    assert [s.name for s in job.steps] == ["S1", "S2"]
    assert job.steps[0].dd_statements[0].inline_data == _numbered("REC1", 10)


@pytest.mark.unit
def test_control_card_text_drops_columns_72_to_80_of_cards_only_issue_115():
    editor = "  DELETE " + "A" * 70
    assert control_card_text(_numbered("  DELETE A.B", 1) + "\nSHORT") == (
        "  DELETE A.B\nSHORT"
    )
    assert control_card_text(editor) == editor


@pytest.mark.unit
def test_numbered_idcams_continuation_still_continues_issue_115():
    # IDCAMS continues a command when "-" is the last character of columns
    # 2-72; the sequence field after it must not hide that.
    jcl = _job(
        _numbered("  DELETE -", 100),
        _numbered("         PROD.OLD.FILE PURGE", 200),
        program="IDCAMS",
        dd="SYSIN",
    )
    analysis = analyze_step(parse_jcl(jcl).steps[0])
    assert analysis is not None
    assert analysis.notes == ["IDCAMS DELETE PROD.OLD.FILE"]


@pytest.mark.unit
def test_numbered_sort_deck_profile_ignores_sequence_field_issue_115():
    jcl = _job(
        _numbered("  SORT FIELDS=COPY", 100),
        program="SORT",
        dd="SYSIN",
    )
    analysis = analyze_step(parse_jcl(jcl).steps[0])
    assert analysis is not None
    assert "COPY" in analysis.notes
    assert not any("00000100" in note for note in analysis.notes)


@pytest.mark.unit
def test_sequence_field_not_scanned_for_sql_issue_115():
    jcl = _job(
        _numbered("  SELECT A FROM T;", 100),
        " " * 72 + "DROP    ",
        program="DSNTEP2",
        dd="SYSIN",
    )
    results = detect_sql_in_job(parse_jcl(jcl))
    assert results[0].sql_statements == [("SELECT", "DML", "SYSIN")]


_MEMBER_WITH_DD = """//MYPROC PROC
//S1 EXEC PGM=IEBGENER
//SYSUT1 DD DSN=A.B,DISP=SHR
// PEND
"""


@pytest.mark.unit
def test_job_with_only_instream_proc_is_not_an_orphan_dd_error_issue_98():
    src = "//J JOB\n" + _MEMBER_WITH_DD
    messages = [e.message for e in validate_jcl(src)]
    assert not any("DD statement found before any EXEC" in m for m in messages)
    # A JOB whose only content is in-stream PROCs is how a PROC-library
    # member is wrapped for parsing (the backend's synthetic JOB card), so
    # its procedures count as its content (#100).
    assert "Job must contain at least one execution step" not in messages
    parse_jcl(src, strict_mode=True)


def _dd_names(step: Step | ConditionalBlock) -> list[str]:
    assert isinstance(step, Step)
    return [dd.name for dd in step.dd_statements]


@pytest.mark.unit
class TestJobLevelDdBeforeInstreamProc:
    """#103: a job-level DD before an in-stream PROC is not moved into it."""

    SRC = (
        "//J JOB\n"
        "//JOBLIB DD DSN=A.LOAD,DISP=SHR\n"
        "//SYSCHK DD DSN=CHK.DS,DISP=OLD\n"
        "//P PROC\n"
        "//PS1 EXEC PGM=A\n"
        "// PEND\n"
        "//S1 EXEC P\n"
        "//S2 EXEC P\n"
    )

    def test_procedure_definition_untouched(self) -> None:
        job = parse_jcl(self.SRC)
        assert _dd_names(job.procedures[0].steps[0]) == []

    def test_dd_attaches_to_first_job_level_step(self) -> None:
        job = parse_jcl(self.SRC)
        assert [dd.name for dd in job.joblib_dds] == ["JOBLIB"]
        assert _dd_names(job.steps[0]) == ["SYSCHK"]
        assert _dd_names(job.steps[1]) == []
        assert job.warnings == []

    def test_same_as_without_the_proc_in_between(self) -> None:
        plain = parse_jcl(
            "//J JOB\n"
            "//JOBLIB DD DSN=A.LOAD,DISP=SHR\n"
            "//SYSCHK DD DSN=CHK.DS,DISP=OLD\n"
            "//S1 EXEC PGM=X\n"
        )
        assert _dd_names(plain.steps[0]) == _dd_names(parse_jcl(self.SRC).steps[0])

    def test_not_copied_into_every_expansion(self) -> None:
        exploded = explode_job(parse_jcl(self.SRC))
        by_name = {s.name: _dd_names(s) for s in exploded.steps}
        assert by_name["S2.PS1"] == []

    def test_dd_before_first_proc_exec_stays_in_proc(self) -> None:
        job = parse_jcl(
            "//J JOB\n"
            "//SYSCHK DD DSN=CHK.DS,DISP=OLD\n"
            "//P PROC\n"
            "//PDD DD DSN=P.DS,DISP=SHR\n"
            "//PS1 EXEC PGM=A\n"
            "// PEND\n"
            "//S1 EXEC P\n"
        )
        assert _dd_names(job.procedures[0].steps[0]) == ["PDD"]
        assert _dd_names(job.steps[0]) == ["SYSCHK"]

    def test_proc_dd_with_no_proc_step_is_warned(self) -> None:
        job = parse_jcl(
            "//J JOB\n//P PROC\n//PDD DD DSN=P.DS,DISP=SHR\n// PEND\n//S1 EXEC PGM=X\n"
        )
        assert _dd_names(job.steps[0]) == []
        assert any(
            "PROC P has DD statement(s) but no EXEC step" in w and "PDD" in w
            for w in job.warnings
        )

    def test_job_dd_with_no_job_step_still_warned(self) -> None:
        job = parse_jcl(
            "//J JOB\n"
            "//SYSCHK DD DSN=CHK.DS,DISP=OLD\n"
            "//P PROC\n"
            "//PS1 EXEC PGM=A\n"
            "// PEND\n"
        )
        assert _dd_names(job.procedures[0].steps[0]) == []
        assert any("no EXEC step" in w and "SYSCHK" in w for w in job.warnings)


# ---------------------------------------------------------------------------
# Pass 28: a stray NUL does not make valid JCL "Not a JCL file"
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestNulBytes:
    JOB = "//J JOB 1\n//S EXEC PGM=X\n//IN DD *\nA\n/*\n"

    def test_trailing_nul_padding_is_jcl(self) -> None:
        assert validate_jcl(self.JOB + "\x00" * 50) == []

    def test_nul_in_instream_data_is_jcl(self) -> None:
        assert validate_jcl(self.JOB.replace("\nA\n", "\nA\x00B\n")) == []

    def test_nul_in_first_record_is_binary(self) -> None:
        errors = validate_jcl("\x00\x01//J JOB 1\n//S EXEC PGM=X\n")
        assert [e.message for e in errors] == [
            "Not a JCL file: binary content (NUL bytes)"
        ]

    def test_mostly_control_characters_is_binary(self) -> None:
        noise = "".join(chr(i % 32) for i in range(2000))
        errors = validate_jcl(self.JOB + noise)
        assert [e.message for e in errors] == [
            "Not a JCL file: binary content (NUL bytes)"
        ]


class TestJobLevelXmitInlineData:
    """A job-level XMIT (no enclosing step) must still consume its inline
    data block instead of letting the transmitted lines fall through to
    parse_statement() and raise as invalid JCL."""

    def test_job_level_xmit_data_consumed_without_crash(self):
        jcl = (
            "//MYJOB JOB (ACCT)\n"
            "//XMITST XMIT DEST=NODE\n"
            "transmitted line 1\n"
            "transmitted line 2\n"
            "/*\n"
            "//STEP1 EXEC PGM=A\n"
        )
        job = parse_jcl(jcl)
        assert [s.name for s in job.steps] == ["STEP1"]

    def test_step_level_xmit_still_attaches_dd(self):
        jcl = (
            "//MYJOB JOB (ACCT)\n"
            "//STEP1 EXEC PGM=A\n"
            "//XMITST XMIT DEST=NODE\n"
            "transmitted line 1\n"
            "/*\n"
        )
        job = parse_jcl(jcl)
        assert job.steps[0].get_dd("XMITST") is not None


class TestInStreamDataDetectionMatchesTheBuilder:
    """The pre-scan that marks in-stream data used substring matching
    (``" DD DATA" in line``) while the builder used the parsed operands, so
    spacing alone could make them disagree: the data records then went through
    statement parsing and lost their tails."""

    def test_extra_blanks_before_data_keyword(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=X\n"
            "//SYSIN     DD    DATA\n"
            "//THIS IS DATA NOT JCL\n"
            "/*\n"
            "//D2 DD SYSOUT=*\n"
        )
        step = parse_jcl(jcl).steps[0]
        assert step.get_dd("SYSIN").inline_data == "//THIS IS DATA NOT JCL"
        assert step.get_dd("D2") is not None

    def test_extra_blanks_before_star(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=X\n"
            "//SYSIN     DD    *\n"
            "  SORT FIELDS=COPY\n"
            "/*\n"
        )
        assert parse_jcl(jcl).steps[0].get_dd("SYSIN").inline_data == (
            "  SORT FIELDS=COPY"
        )

    def test_quoted_delimiter(self):
        jcl = (
            "//J JOB (A)\n"
            "//S1 EXEC PGM=X\n"
            "//SYSIN DD DATA,DLM='@@'\n"
            "//STILL DATA\n"
            "@@\n"
            "//D2 DD SYSOUT=*\n"
        )
        step = parse_jcl(jcl).steps[0]
        assert step.get_dd("SYSIN").inline_data == "//STILL DATA"
        assert step.get_dd("D2") is not None
