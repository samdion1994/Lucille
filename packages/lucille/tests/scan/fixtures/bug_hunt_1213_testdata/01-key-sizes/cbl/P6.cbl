       IDENTIFICATION DIVISION.
       PROGRAM-ID. P6.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TXNF ASSIGN TO TXNDD.
           SELECT AF ASSIGN TO ADD
              ORGANIZATION IS INDEXED ACCESS IS RANDOM
              RECORD KEY IS A-ID.
           SELECT BF ASSIGN TO BDD
              ORGANIZATION IS INDEXED ACCESS IS RANDOM
              RECORD KEY IS B-ID.
           SELECT CF ASSIGN TO CDD
              ORGANIZATION IS INDEXED ACCESS IS RANDOM
              RECORD KEY IS C-ID.
           SELECT DF ASSIGN TO DDD
              ORGANIZATION IS INDEXED ACCESS IS RANDOM
              RECORD KEY IS D-ID.
           SELECT EF ASSIGN TO EDD
              ORGANIZATION IS INDEXED ACCESS IS RANDOM
              RECORD KEY IS E-ID.
       DATA DIVISION.
       FILE SECTION.
       FD TXNF.
       01 TXN-REC.
          05 TXN-A       PIC 9(9).
          05 TXN-B       PIC 9(5).
          05 TXN-C       PIC X(5).
          05 TXN-D       PIC S9(7) COMP-3.
          05 TXN-E       PIC 9(6).
       FD AF.
       01 A-REC.
          05 A-ID        PIC S9(9) COMP-3.
          05 A-NAME      PIC X(10).
       FD BF.
       01 B-REC.
          05 B-ID        PIC 9(9).
          05 B-NAME      PIC X(10).
       FD CF.
       01 C-REC.
          05 C-ID        PIC X(8).
          05 C-NAME      PIC X(10).
       FD DF.
       01 D-REC.
          05 D-ID        PIC 9(7).
          05 D-NAME      PIC X(10).
       FD EF.
       01 E-REC.
          05 E-ID        PIC 9(6).
          05 E-NAME      PIC X(10).
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X VALUE 'N'.
       01 WS-HOLD PIC 9(6).
       PROCEDURE DIVISION.
           OPEN INPUT TXNF AF BF CF DF EF
           PERFORM UNTIL WS-EOF = 'Y'
              READ TXNF AT END MOVE 'Y' TO WS-EOF
              NOT AT END PERFORM 100-LOOKUP
              END-READ
           END-PERFORM
           GOBACK.
       100-LOOKUP.
           MOVE TXN-A TO A-ID
           READ AF INVALID KEY DISPLAY 'NO A' END-READ
           MOVE TXN-B TO B-ID
           READ BF INVALID KEY DISPLAY 'NO B' END-READ
           MOVE TXN-C TO C-ID
           READ CF INVALID KEY DISPLAY 'NO C' END-READ
           MOVE TXN-D TO D-ID
           READ DF INVALID KEY DISPLAY 'NO D' END-READ
           MOVE TXN-E TO WS-HOLD
           ADD 1 TO WS-HOLD
           MOVE WS-HOLD TO E-ID
           READ EF INVALID KEY DISPLAY 'NO E' END-READ.
