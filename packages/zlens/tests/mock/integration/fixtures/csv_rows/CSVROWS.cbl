       IDENTIFICATION DIVISION.
       PROGRAM-ID. CSVROWS.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-FILE ASSIGN TO "CUST"
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-CUST-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-FILE.
       01  CUST-REC.
           05  CUST-ID           PIC 9(4).
           05  CUST-NAME         PIC X(12).
           05  CUST-BAL          PIC S9(5)V99.
       WORKING-STORAGE SECTION.
       01  WS-CUST-STATUS        PIC XX.
       01  WS-COUNT              PIC 9(4) VALUE 0.
       01  WS-TOTAL              PIC S9(7)V99 VALUE 0.
       01  WS-LAST-NAME          PIC X(12).
       01  WS-FLAGGED            PIC 9(4) VALUE 0.
       01  HV-RATE               PIC 9V999.
       01  HV-CODE               PIC X(3).
       01  WS-RATE-SUM           PIC 9(3)V999 VALUE 0.
       01  WS-CODES              PIC X(30) VALUE SPACES.
       01  WS-PTR                PIC 99 VALUE 1.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       PROCEDURE DIVISION.
       SUM-CUSTOMERS.
           OPEN INPUT CUST-FILE
           READ CUST-FILE
           PERFORM UNTIL WS-CUST-STATUS NOT = "00"
               ADD 1 TO WS-COUNT
               ADD CUST-BAL TO WS-TOTAL
               MOVE CUST-NAME TO WS-LAST-NAME
               IF CUST-BAL < 0
                   ADD 1 TO WS-FLAGGED
               END-IF
               READ CUST-FILE
           END-PERFORM
           CLOSE CUST-FILE.
       SUM-RATES.
           EXEC SQL OPEN RATE_CUR END-EXEC
           PERFORM UNTIL SQLCODE NOT = 0
               EXEC SQL
                   FETCH RATE_CUR INTO :HV-CODE, :HV-RATE
               END-EXEC
               IF SQLCODE = 0
                   ADD HV-RATE TO WS-RATE-SUM
                   STRING HV-CODE DELIMITED BY SPACE
                       INTO WS-CODES WITH POINTER WS-PTR
               END-IF
           END-PERFORM
           EXEC SQL CLOSE RATE_CUR END-EXEC.
