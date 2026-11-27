"""Generated setup a compiler can take (2026-11-16 partial run): a name
declared twice in one group is not MOVEd to (MODCE010, AIBLOC02.cpy), and
a large OCCURS table is not filled entry by entry (MODCT800: two
6,000-entry tables made a 576K-line suite cobc could not compile)."""

from __future__ import annotations

from lucille.mock.dsl.generator.rows import OCCURS_SETUP_CAP
from tests.mock.unit._generate import _generate

DUPLICATE_NAMES = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DUPN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-X PIC X.
       LINKAGE SECTION.
       01  WSAIB-BLOC.
           05  WSAIB-ID       PIC X(8).
           05  WSAIB-FILLER8  PIC X(8).
           05  WSAIB-RC       PIC S9(8) COMP.
           05  WSAIB-FILLER8  PIC X(8).
       PROCEDURE DIVISION USING WSAIB-BLOC.
           IF WSAIB-RC = 0
              MOVE 'Y' TO WS-X
           END-IF
           GOBACK.
"""

BIG_TABLE = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BIGTAB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-I PIC 9(5).
       01  WS-TOT PIC 9(9) VALUE 0.
       LINKAGE SECTION.
       01  LK-AREA.
           05  LK-NB      PIC 9(5).
           05  LK-TAB OCCURS 6000 TIMES.
               10  LK-CODE   PIC X(4).
               10  LK-MT     PIC 9(5).
       PROCEDURE DIVISION USING LK-AREA.
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > LK-NB
               ADD LK-MT (WS-I) TO WS-TOT
           END-PERFORM
           GOBACK.
"""


def test_a_name_declared_twice_in_one_group_is_not_set(tmp_path):
    cut = _generate(tmp_path, "DUPN", DUPLICATE_NAMES, "--seed", "1")
    assert "TO WSAIB-FILLER8" not in cut
    assert "WSAIB-FILLER8 is declared more than once" in cut
    assert "TO WSAIB-ID" in cut


def test_a_large_table_sets_only_its_first_entries(tmp_path):
    cut = _generate(tmp_path, "BIGTAB", BIG_TABLE, "--seed", "1")
    assert f"TO LK-MT({OCCURS_SETUP_CAP})" in cut
    assert f"TO LK-MT({OCCURS_SETUP_CAP + 1})" not in cut
    assert f"only the first {OCCURS_SETUP_CAP} entries" in cut
    assert len(cut.splitlines()) < 100
