       IDENTIFICATION DIVISION.
       PROGRAM-ID. VRT1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE.
           SELECT OUT-FILE ASSIGN TO OUTFILE.
       DATA DIVISION.
       FILE SECTION.
       FD IN-FILE.
       01 IN-REC.
          05 IN-KEY           PIC X(6).
          05 IN-AMT           PIC 9(5).
          05 IN-FLAG          PIC X.
          05 IN-NAME          PIC X(8).
          05 IN-CODE          PIC X(4).
       FD OUT-FILE.
       01 OUT-REC.
          05 OUT-KEY          PIC X(6).
          05 OUT-AMT          PIC 9(7).
          05 OUT-NAME         PIC X(8).
          05 OUT-TAG          PIC X(4).
          05 OUT-BIG          PIC 9(7).
          05 OUT-PART.
             10 OUT-P1        PIC X(3).
             10 OUT-P2        PIC X(3).
          05 OUT-NOTE         PIC X(10).
       WORKING-STORAGE SECTION.
       01 WS-REC.
          05 WS-KEY           PIC X(6).
          05 WS-AMT           PIC 9(5).
          05 WS-FLAG          PIC X.
          05 WS-NAME          PIC X(8).
          05 WS-CODE          PIC X(4).
       01 WS-SPLIT.
          05 WS-S1            PIC X(3).
          05 WS-S2            PIC X(3).
       01 WS-GRP.
          05 WS-G1            PIC X(4).
          05 FILLER           PIC X(4).
          05 WS-G2            PIC 9(3).
       01 WS-OUT.
          05 WO-KEY           PIC X(6).
          05 WO-AMT           PIC 9(7).
          05 WO-NAME          PIC X(8).
          05 WO-TAG           PIC X(4).
          05 WO-BIG           PIC 9(7).
          05 WO-PART          PIC X(6).
          05 WO-NOTE          PIC X(10).
       01 WS-TOTAL            PIC 9(7) VALUE ZERO.
       PROCEDURE DIVISION.
       0000-MAIN.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           READ IN-FILE INTO WS-REC
           MOVE SPACES TO WS-OUT
           PERFORM 1000-KEYS THRU 1100-AMOUNTS
           PERFORM 3000-GROUPS
           IF WS-FLAG = 'Y'
              MOVE 'HIGH' TO WO-TAG
           ELSE
              MOVE 'LOW ' TO WO-TAG
           END-IF
           STRING WS-CODE DELIMITED BY SIZE
                  '-X' DELIMITED BY SIZE INTO WO-NOTE
           WRITE OUT-REC FROM WS-OUT
           CLOSE IN-FILE OUT-FILE
           GOBACK.
       1000-KEYS.
           MOVE WS-KEY TO WS-SPLIT
           MOVE WS-S2 TO WO-PART
           MOVE WS-NAME TO WO-NAME.
       1100-AMOUNTS.
           MOVE WS-AMT TO WO-AMT
           ADD WS-AMT TO WS-TOTAL
           MOVE ZERO TO WS-TOTAL
           MOVE WS-TOTAL TO WO-BIG.
       2000-NEVER.
           MOVE WS-KEY TO WO-KEY.
       3000-GROUPS.
           MOVE WS-NAME TO WS-GRP
           INITIALIZE WS-GRP
           MOVE WS-GRP TO WO-KEY.
