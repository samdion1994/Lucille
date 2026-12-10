       IDENTIFICATION DIVISION.
       PROGRAM-ID. PART.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INF ASSIGN TO INDD.
       DATA DIVISION.
       FILE SECTION.
       FD INF RECORDING MODE F.
       01 IN-REC PIC X(20).
       WORKING-STORAGE SECTION.
       01 WS-AREA.
          05 WS-IN.
             10 WS-NAME  PIC X(10).
             10 WS-QTY   PIC 9(5).
             10 WS-CODE  PIC X(5).
          05 WS-TOTAL    PIC S9(9) COMP-3.
          05 WS-COUNT    PIC 9(4).
       PROCEDURE DIVISION.
           OPEN INPUT INF
           READ INF INTO WS-IN
           ADD WS-QTY TO WS-TOTAL
           CLOSE INF
           GOBACK.
