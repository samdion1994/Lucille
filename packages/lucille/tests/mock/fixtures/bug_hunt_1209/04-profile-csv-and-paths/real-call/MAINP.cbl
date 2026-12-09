       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINP.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-N               PIC 9(3) VALUE 5.
       01  WS-R               PIC 9(5) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'SUBP' USING WS-N WS-R
           GOBACK.
