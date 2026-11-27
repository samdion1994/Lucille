"""Multi-job decks: ``split_deck``, ``parse_deck`` and the ``JOB_CARD`` pattern."""

import pytest

from lucille.jcl.api import JOB_CARD, DeckError, has_job_card, parse_deck, split_deck

pytestmark = pytest.mark.unit

TWO_JOBS = """\
//JOBA     JOB (ACCT),'A'
//S1       EXEC PGM=PROGA
//JOBB     JOB (ACCT),'B'
//S1       EXEC PGM=PROGB
//S2       EXEC PGM=PROGC
"""


class TestJobCard:
    @pytest.mark.parametrize(
        "record",
        [
            "//PAYROLL  JOB (ACCT),'X'",
            "//A JOB",
            "//$X@#1234 JOB 1",
            "// JOB (ACCT)",  # nameless: an error, but still a JOB card
            "//lower   job",
        ],
    )
    def test_matches_a_job_statement(self, record: str) -> None:
        assert JOB_CARD.match(record)

    @pytest.mark.parametrize(
        "record",
        [
            "//* SAMPLE JOB STREAM",
            "//*NAME JOB",
            "//STEP1 EXEC PGM=JOB",
            "//NAME JOBLIB DD DSN=X",
            "//TOOLONGNAME JOB",
            "//1ABC JOB",
            "JOB",
        ],
    )
    def test_rejects_other_records(self, record: str) -> None:
        assert not JOB_CARD.match(record)

    def test_names_the_job(self) -> None:
        match = JOB_CARD.match("//PAYROLL  JOB (ACCT)")
        assert match is not None
        assert match.group(1) == "PAYROLL"

    def test_searches_a_whole_member(self) -> None:
        assert JOB_CARD.search("//* header\n//X JOB\n//S EXEC PGM=P\n")
        assert not JOB_CARD.search("//P PROC\n//S EXEC PGM=P\n")


class TestHasJobCard:
    def test_a_named_job_card_makes_a_job(self) -> None:
        assert has_job_card("//* header\n//POST JOB (1)\n//S EXEC PGM=A\n")

    def test_a_nameless_job_card_does_not(self) -> None:
        assert not has_job_card("// JOB nothing\n")

    def test_a_named_card_after_a_nameless_one_counts(self) -> None:
        assert has_job_card("// JOB\n//REAL JOB\n")

    def test_a_proc_or_a_comment_does_not(self) -> None:
        assert not has_job_card("//P PROC\n//S EXEC PGM=X\n")
        assert not has_job_card("//* SAMPLE JOB STREAM\n")


class TestSplitDeck:
    def test_one_job_comes_back_whole(self) -> None:
        text = "//JOBA JOB\n//S1 EXEC PGM=X\n"
        assert split_deck(text) == [(0, text)]

    def test_splits_at_each_job_card(self) -> None:
        parts = split_deck(TWO_JOBS)
        assert [offset for offset, _ in parts] == [0, 2]
        assert parts[0][1].startswith("//JOBA")
        assert parts[1][1].startswith("//JOBB")
        assert parts[1][1].endswith("PGM=PROGC\n")

    def test_lines_before_the_first_job_go_with_it(self) -> None:
        text = "//* prologue\n" + TWO_JOBS
        parts = split_deck(text)
        assert [offset for offset, _ in parts] == [0, 3]
        assert parts[0][1].startswith("//* prologue\n//JOBA")

    def test_dd_star_data_ends_at_a_job_card(self) -> None:
        # ``DD *`` data ends at the next ``//`` record, so the JOB card there
        # is a statement and starts the second job.
        text = (
            "//JOBA JOB\n"
            "//S1 EXEC PGM=IEBGENER\n"
            "//SYSUT1 DD *\n"
            "//JOBB JOB\n"
            "//S2 EXEC PGM=X\n"
        )
        assert [offset for offset, _ in split_deck(text)] == [0, 3]

    def test_a_job_card_in_dd_data_is_data(self) -> None:
        text = (
            "//JOBA JOB\n"
            "//S1 EXEC PGM=IEBGENER\n"
            "//SYSUT1 DD DATA,DLM=$$\n"
            "//JOBB JOB\n"
            "$$\n"
        )
        assert len(split_deck(text)) == 1


class TestParseDeck:
    def test_parses_each_job(self) -> None:
        jobs = parse_deck(TWO_JOBS, enable_external_procs=False)
        assert [j.job.name for j in jobs if j.job] == ["JOBA", "JOBB"]
        assert [len(j.job.steps) for j in jobs if j.job] == [1, 2]
        assert all(not j.errors for j in jobs)
        assert [j.offset for j in jobs] == [0, 2]

    def test_a_bad_job_does_not_cost_the_others(self) -> None:
        text = (
            "//JOBA JOB\n"
            "//S1 EXEC PGM=A\n"
            "//JOBB JOB\n"
            "//S1 EXEC PGM=B,REGION=(\n"
            "//JOBC JOB\n"
            "//S1 EXEC PGM=C\n"
        )
        jobs = parse_deck(text, enable_external_procs=False)
        assert [j.job is not None for j in jobs] == [True, False, True]
        (error,) = jobs[1].errors
        assert isinstance(error, DeckError)
        assert error.line == 4  # the deck line, not the job's
        assert error.message
        assert jobs[2].job is not None and jobs[2].job.name == "JOBC"

    def test_a_member_without_job_card_is_one_part(self) -> None:
        text = "//P PROC\n//S EXEC PGM=X\n// PEND\n"
        (only,) = parse_deck(text, enable_external_procs=False)
        assert only.offset == 0 and only.job is not None
        assert only.job.procedures

    def test_a_proc_before_the_first_job_is_every_jobs(self) -> None:
        text = (
            "//P PROC\n"
            "//S EXEC PGM=X\n"
            "// PEND\n"
            "//JOBA JOB\n"
            "//S1 EXEC P\n"
            "//JOBB JOB\n"
            "//P PROC\n"
            "//S EXEC PGM=OWN\n"
            "// PEND\n"
            "//S2 EXEC P\n"
            "//JOBC JOB\n"
            "//S3 EXEC P\n"
        )
        jobs = parse_deck(text, enable_external_procs=False)
        procs = [[p.name for p in j.job.procedures] for j in jobs if j.job]
        assert procs == [["P"], ["P"], ["P"]]
        # JOBB keeps its own P; the others borrow the deck's (deck line 1).
        assert jobs[1].job is not None
        assert jobs[1].job.procedures[0].steps[0].program == "OWN"
        assert jobs[2].job is not None
        assert jobs[2].job.procedures[0].line_number == 1


class TestJobRecordAfterNullStatement:
    def test_an_invalid_job_name_after_a_null_statement_is_still_an_error(
        self,
    ) -> None:
        # The JOB builder's own looser test sees the card, so the second job
        # is reported rather than skipped with the records after the null.
        text = "//JOBA JOB\n//S1 EXEC PGM=A\n//\n//JOBNAME12 JOB\n//S2 EXEC PGM=B\n"
        (only,) = parse_deck(text, enable_external_procs=False)
        assert only.job is None
        assert "JOB" in only.errors[0].message


def test_job_card_name_and_operation_share_a_record() -> None:
    assert not has_job_card("//A\nJOB X\n")
