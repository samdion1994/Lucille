       IDENTIFICATION DIVISION.
       PROGRAM-ID. VRT2.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
           SELECT OUT-FILE ASSIGN TO OUTFILE.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC.
          05 IN-A             PIC 9(4).
          05 IN-B             PIC 9(4).
          05 IN-C             PIC X(6).
          05 IN-D             PIC 9(2).
       FD OUT-FILE.
       01 OUT-REC.
          05 OUT-Q            PIC 9(6).
          05 OUT-R            PIC 9(6).
          05 OUT-M            PIC 9(8).
          05 OUT-S            PIC 9(6).
          05 OUT-T            PIC X(6).
          05 OUT-U            PIC X(6).
          05 OUT-N            PIC 9(4).
          05 OUT-K            PIC 9(4).
          05 OUT-I            PIC 9(4).
          05 OUT-L            PIC X(6).
       WORKING-STORAGE SECTION.
       01 WS-Q                PIC 9(6).
       01 WS-R                PIC 9(6).
       01 WS-M                PIC 9(8).
       01 WS-S                PIC 9(3).
       01 WS-T                PIC X(6).
       01 WS-U1               PIC X(3).
       01 WS-U2               PIC X(3).
       01 WS-N                PIC 9(4).
       01 WS-K                PIC 9(4).
       01 WS-TBL.
          05 WS-ENT OCCURS 3  PIC 9(4).
       01 WS-IX               PIC 9.
       01 WS-FLAG             PIC X.
          88 WS-ON            VALUE 'Y'.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           READ IN-FILE
           INITIALIZE OUT-REC
           DIVIDE IN-A BY 7 GIVING WS-Q REMAINDER WS-R
           MOVE IN-B TO WS-M
           MULTIPLY 3 BY WS-M
           COMPUTE WS-S = IN-A * 10
              ON SIZE ERROR CONTINUE
           END-COMPUTE
           MOVE IN-C TO WS-T
           INSPECT WS-T REPLACING ALL 'A' BY 'B'
           MOVE SPACES TO WS-U1 WS-U2
           UNSTRING IN-C DELIMITED BY ',' INTO WS-U1 WS-U2
           INSPECT IN-C TALLYING WS-N FOR ALL 'X'
           MOVE ZERO TO WS-N
           ACCEPT WS-K FROM DATE
           MOVE 1 TO WS-IX
           MOVE IN-B TO WS-ENT(WS-IX)
           SET WS-ON TO TRUE
           MOVE WS-Q TO OUT-Q
           MOVE WS-R TO OUT-R
           MOVE WS-M TO OUT-M
           MOVE WS-S TO OUT-S
           MOVE WS-T TO OUT-T
           STRING WS-U1 WS-U2 DELIMITED BY SIZE INTO OUT-U
           MOVE WS-N TO OUT-N
           MOVE ZERO TO OUT-K
           MOVE WS-ENT(1) TO OUT-I
           PERFORM VARYING WS-IX FROM 1 BY 1 UNTIL WS-IX > IN-D
              MOVE IN-C TO OUT-L
           END-PERFORM
           WRITE OUT-REC
           CLOSE IN-FILE OUT-FILE
           GOBACK.
