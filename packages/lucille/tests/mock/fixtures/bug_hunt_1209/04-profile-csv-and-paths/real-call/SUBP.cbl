       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUBP.
       DATA DIVISION.
       LINKAGE SECTION.
       01  L-N                PIC 9(3).
       01  L-R                PIC 9(5).
       PROCEDURE DIVISION USING L-N L-R.
       MAIN-PARA.
           COMPUTE L-R = L-N * L-N
           GOBACK.
