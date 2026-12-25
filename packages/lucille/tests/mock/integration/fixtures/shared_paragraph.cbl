       IDENTIFICATION DIVISION.
       PROGRAM-ID. SHAREDP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MODE      PIC X VALUE "A".
       01  WS-OUT       PIC X(10) VALUE SPACES.
       01  WS-COUNT     PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-SEC SECTION.
       MAIN-PARA.
           PERFORM A-START
           PERFORM SEC-B
           GOBACK.
       SEC-A SECTION.
       A-START.
           PERFORM DO-WORK.
       DO-WORK.
           ADD 1 TO WS-COUNT
           CALL "SUBA" USING WS-OUT.
       SEC-B SECTION.
       B-START.
           PERFORM DO-WORK OF SEC-B.
           IF WS-MODE = "A"
               MOVE "THEN" TO WS-OUT
           ELSE MOVE "ELSE" TO WS-OUT
           END-IF.
       DO-WORK.
           ADD 10 TO WS-COUNT
           IF WS-COUNT > 0 ADD 100 TO WS-COUNT
           END-IF
           CALL "SUBB" USING WS-OUT.
