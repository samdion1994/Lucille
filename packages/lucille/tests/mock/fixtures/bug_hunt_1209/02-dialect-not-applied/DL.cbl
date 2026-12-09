       IDENTIFICATION DIVISION.
       PROGRAM-ID. DL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-A               PIC X VALUE 'A'.
       01  WS-1               PIC X VALUE '1'.
       01  WS-R               PIC X VALUE 'N'.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-A < WS-1
              MOVE 'Y' TO WS-R
           END-IF.
