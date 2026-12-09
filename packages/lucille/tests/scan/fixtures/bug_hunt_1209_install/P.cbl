       IDENTIFICATION DIVISION.
       PROGRAM-ID. P.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  REC.
           05  AMT        PIC S9(5)V99.
           05  REST       PIC X(10).
       01  OUT-AMT        PIC S9(5)V99.
       PROCEDURE DIVISION.
           MOVE AMT TO OUT-AMT.
           GOBACK.
