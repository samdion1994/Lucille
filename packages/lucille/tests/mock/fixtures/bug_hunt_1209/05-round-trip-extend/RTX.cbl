       IDENTIFICATION DIVISION.
       PROGRAM-ID. RTX.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT LOG-FILE ASSIGN TO LOGFILE
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-LOG-STAT.
       DATA DIVISION.
       FILE SECTION.
       FD  LOG-FILE.
       01  LOG-REC.
           05 LOG-ID          PIC X(4).
           05 LOG-AMT         PIC 9(5).
       WORKING-STORAGE SECTION.
       01  WS-LOG-STAT        PIC XX.
       01  WS-CNT             PIC 9(3) VALUE 0.
       01  WS-TOT             PIC 9(7) VALUE 0.
       01  WS-EOF             PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN EXTEND LOG-FILE
           IF WS-LOG-STAT NOT = '00'
              DISPLAY 'OPEN FAILED ' WS-LOG-STAT
              GOBACK
           END-IF
           MOVE 'R001' TO LOG-ID
           MOVE 125 TO LOG-AMT
           WRITE LOG-REC
           CLOSE LOG-FILE
           OPEN INPUT LOG-FILE
           PERFORM UNTIL WS-EOF = 'Y'
              READ LOG-FILE
                 AT END MOVE 'Y' TO WS-EOF
                 NOT AT END
                    ADD 1 TO WS-CNT
                    ADD LOG-AMT TO WS-TOT
              END-READ
           END-PERFORM
           CLOSE LOG-FILE
           GOBACK.
