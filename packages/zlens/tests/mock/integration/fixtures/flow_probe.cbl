       IDENTIFICATION DIVISION.
       PROGRAM-ID. PROBE.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MODE               PIC X VALUE "A".
       01  WS-X                  PIC 9(4) VALUE 0.
       01  WS-I                  PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-MODE = "A"
               PERFORM PATH-A
           ELSE
               PERFORM PATH-B 3 TIMES
           END-IF.
       FALL-PARA.
           ADD 100 TO WS-X.
       END-PARA.
           EXIT.
       PATH-A.
           ADD 1 TO WS-X.
       PATH-B.
           ADD 2 TO WS-X.
