       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAINA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY PGMNAMES.
       01 WS-DYN PIC X(8) VALUE 'DYNB'.
       PROCEDURE DIVISION.
           CALL WS-PGM-C.
           CALL WS-DYN.
           CALL 'BENTRY'.
           CALL 'QUOTED1'.
           CALL 'INITP'.
           COPY ERRPROC.
           GOBACK.
