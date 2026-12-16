       IDENTIFICATION DIVISION.
       PROGRAM-ID. SAMELN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-MODE      PIC X VALUE "A".
       01  WS-SUB       PIC X VALUE "1".
       01  WS-OUT       PIC X(10) VALUE SPACES.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-MODE = "A"
               MOVE "THEN" TO WS-OUT
           ELSE MOVE "ELSE" TO WS-OUT
           END-IF
           IF WS-MODE = "C" MOVE "C" TO WS-OUT
           ELSE IF WS-SUB = "1" MOVE "X1" TO WS-OUT
                    CALL "SUB1" USING WS-OUT
                ELSE MOVE "X2" TO WS-OUT
                    CALL "SUB2" USING WS-OUT
                END-IF
           END-IF
           EVALUATE WS-MODE
               WHEN "A" MOVE "WA" TO WS-OUT
               WHEN OTHER CONTINUE
           END-EVALUATE
           GOBACK.
