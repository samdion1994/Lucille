       IDENTIFICATION DIVISION.
       PROGRAM-ID. VR.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT V-FILE ASSIGN TO VFILE
               FILE STATUS IS WS-ST.
       DATA DIVISION.
       FILE SECTION.
       FD  V-FILE
           RECORD VARYING FROM 5 TO 20 DEPENDING ON WS-LEN.
       01  V-REC              PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-ST              PIC XX.
       01  WS-OPENST          PIC XX.
       01  WS-LEN             PIC 9(4) COMP.
       01  WS-GOT             PIC X(20).
       01  WS-GOTLEN          PIC 9(4).
       PROCEDURE DIVISION.
       WRITE-PARA.
           OPEN OUTPUT V-FILE
           MOVE 'HELLO' TO V-REC
           MOVE 5 TO WS-LEN
           WRITE V-REC
           CLOSE V-FILE.
       READ-PARA.
           OPEN INPUT V-FILE
           MOVE WS-ST TO WS-OPENST
           READ V-FILE
           MOVE V-REC TO WS-GOT
           MOVE WS-LEN TO WS-GOTLEN
           CLOSE V-FILE.
       BOTH-PARA.
           PERFORM WRITE-PARA
           PERFORM READ-PARA.
