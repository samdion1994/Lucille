       IDENTIFICATION DIVISION.
       PROGRAM-ID. VRT3.
      * Value reach sample 3: a table filled through literal, constant
      * and loop subscripts, an EVALUATE on a flag the program sets, an
      * IF on a counter it sets, reference modification and STRING.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE
               ORGANIZATION IS LINE SEQUENTIAL.
           SELECT OUT-FILE ASSIGN TO OUTFILE
               ORGANIZATION IS LINE SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC.
          05 IN-KEY           PIC X(6).
          05 IN-AMT           PIC 9(5).
          05 IN-CODE          PIC X(4).
          05 IN-NAME          PIC X(8).
       FD OUT-FILE.
       01 OUT-REC.
          05 OUT-A            PIC X(6).
          05 OUT-B            PIC X(6).
          05 OUT-C            PIC 9(7).
          05 OUT-D            PIC X(8).
          05 OUT-E            PIC X(4).
          05 OUT-F            PIC 9(7).
       WORKING-STORAGE SECTION.
       01 WS-MODE             PIC X VALUE SPACE.
          88 MODE-DAILY       VALUE 'D'.
          88 MODE-MONTHLY     VALUE 'M'.
       01 WS-IX               PIC 9 VALUE 1.
       01 WS-J                PIC 9 VALUE 1.
       01 WS-TAB.
          05 WS-ENT OCCURS 3 TIMES.
             10 WS-E-CODE     PIC X(6).
             10 WS-E-AMT      PIC S9(7) COMP-3.
       01 WS-BUF              PIC X(8) VALUE SPACES.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           READ IN-FILE
           INITIALIZE WS-TAB
           SET MODE-DAILY TO TRUE
           MOVE IN-KEY TO WS-E-CODE(2)
           MOVE 3 TO WS-IX
           MOVE IN-AMT TO WS-E-AMT(WS-IX)
           PERFORM VARYING WS-J FROM 1 BY 1 UNTIL WS-J > 3
               MOVE IN-CODE TO WS-E-CODE(WS-J)
           END-PERFORM
           MOVE WS-E-CODE(2) TO OUT-A
           MOVE WS-E-AMT(3) TO OUT-C
           MOVE WS-E-AMT(1) TO OUT-F
           EVALUATE TRUE
               WHEN MODE-MONTHLY
                   MOVE IN-NAME TO OUT-D
               WHEN MODE-DAILY
                   MOVE IN-KEY TO OUT-B
               WHEN OTHER
                   MOVE IN-NAME TO OUT-B
           END-EVALUATE
           IF WS-IX = 3
               MOVE IN-NAME(1:4) TO OUT-E
           ELSE
               MOVE IN-KEY(1:4) TO OUT-E
           END-IF
           MOVE IN-NAME TO WS-BUF
           STRING IN-CODE DELIMITED BY SIZE
                  '-' DELIMITED BY SIZE
                  INTO WS-BUF
           END-STRING
           MOVE WS-BUF TO OUT-D
           WRITE OUT-REC
           CLOSE IN-FILE OUT-FILE
           GOBACK.
