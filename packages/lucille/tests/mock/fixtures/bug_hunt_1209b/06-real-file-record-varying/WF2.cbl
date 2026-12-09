       IDENTIFICATION DIVISION.
       PROGRAM-ID. WF2.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE
               FILE STATUS IS WS-IN-ST.
           SELECT OUT-FILE ASSIGN TO OUTFILE
               FILE STATUS IS WS-OUT-ST.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE
           RECORD VARYING FROM 5 TO 20 DEPENDING ON WS-LEN.
       01  IN-REC             PIC X(20).
       FD  OUT-FILE.
       01  OUT-REC            PIC X(12).
       WORKING-STORAGE SECTION.
       01  WS-IN-ST           PIC XX.
       01  WS-OUT-ST          PIC XX.
       01  WS-LEN             PIC 9(4) COMP.
       01  WS-AREA            PIC X(30).
       01  WS-LINE.
           05 WS-L-KEY        PIC X(4).
           05 WS-L-AMT        PIC 9(8).
       01  WS-LASTLEN         PIC 9(4).
       01  WS-OPENST          PIC XX.
       01  WS-READST          PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           MOVE WS-IN-ST TO WS-OPENST
           READ IN-FILE INTO WS-AREA
           MOVE WS-IN-ST TO WS-READST
           MOVE WS-LEN TO WS-LASTLEN
           MOVE 'ABCD' TO WS-L-KEY
           MOVE 42 TO WS-L-AMT
           WRITE OUT-REC FROM WS-LINE
           CLOSE IN-FILE OUT-FILE.
