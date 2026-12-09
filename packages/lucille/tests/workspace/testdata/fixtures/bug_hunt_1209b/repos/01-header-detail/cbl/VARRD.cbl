       IDENTIFICATION DIVISION.
       PROGRAM-ID. VARRD.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT VF ASSIGN TO VARDD.
       DATA DIVISION.
       FILE SECTION.
       FD VF RECORDING MODE F.
       01 V-HDR.
          05 V-HTYPE PIC X.
          05 V-HDATE PIC 9(8).
          05 FILLER  PIC X(23).
       01 V-DTL.
          05 V-DTYPE PIC X.
          05 V-ID    PIC 9(6).
          05 V-NAME  PIC X(20).
          05 V-AMT   PIC S9(7)V99 COMP-3.
       WORKING-STORAGE SECTION.
       01 WS-TOT PIC S9(9) COMP-3.
       PROCEDURE DIVISION.
           OPEN INPUT VF
           READ VF
           ADD V-AMT TO WS-TOT
           CLOSE VF
           GOBACK.
