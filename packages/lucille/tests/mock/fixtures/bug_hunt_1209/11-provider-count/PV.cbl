       IDENTIFICATION DIVISION.
       PROGRAM-ID. PV.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-IN              PIC X(12).
       01  WS-OUT             PIC X(12).
       01  WS-N               PIC S9(3)V9 VALUE 0.
       01  WS-M               PIC S9(3)V9 VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE WS-IN TO WS-OUT
           COMPUTE WS-M = WS-N * 2.
