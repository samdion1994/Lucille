       IDENTIFICATION DIVISION.
       PROGRAM-ID. ERRSCEN.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO "CUST"
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS CUST-ID.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC.
           05  CUST-ID           PIC 9(4).
           05  CUST-NAME         PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-RESULT             PIC X(8) VALUE SPACES.
       01  WS-CALL-RESULT        PIC X(8) VALUE SPACES.
       01  WS-AMOUNT             PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN I-O CUST-FILE
           MOVE 1001 TO CUST-ID
           READ CUST-FILE
               INVALID KEY
                   MOVE "NOTFOUND" TO WS-RESULT
               NOT INVALID KEY
                   MOVE "FOUND" TO WS-RESULT
           END-READ
           CALL "PRICER" USING WS-AMOUNT
               ON EXCEPTION
                   MOVE "NOPGM" TO WS-CALL-RESULT
               NOT ON EXCEPTION
                   MOVE "CALLED" TO WS-CALL-RESULT
           END-CALL
           CLOSE CUST-FILE.
