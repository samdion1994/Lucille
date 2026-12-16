       IDENTIFICATION DIVISION.
       PROGRAM-ID. P3.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TXNF ASSIGN TO TXNDD.
       DATA DIVISION.
       FILE SECTION.
       FD TXNF.
       01 TXN-REC.
          05 TXN-CUST     PIC 9(6).
          05 TXN-AMT      PIC S9(7)V99 COMP-3.
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X VALUE 'N'.
       01 WS-IO.
          05 IO-FUNC      PIC X(4).
          05 IO-KEY       PIC 9(6).
          05 IO-NAME      PIC X(20).
       PROCEDURE DIVISION.
           OPEN INPUT TXNF
           PERFORM UNTIL WS-EOF = 'Y'
              READ TXNF AT END MOVE 'Y' TO WS-EOF
              NOT AT END
                 MOVE 'READ' TO IO-FUNC
                 MOVE TXN-CUST TO IO-KEY
                 CALL 'CUSTIO' USING WS-IO
              END-READ
           END-PERFORM
           GOBACK.
