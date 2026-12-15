       IDENTIFICATION DIVISION.
       PROGRAM-ID. P2.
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
              RECORD KEY IS DK-ID.
       DATA DIVISION.
       FILE SECTION.
       FD TXNF.
       01 TXN-FD-REC     PIC X(60).
       FD AF.
       COPY KREC REPLACING ==:P:== BY ==A==.
       FD BF.
       COPY KREC REPLACING ==:P:== BY ==B==.
       FD CF.
       COPY KREC REPLACING ==:P:== BY ==C==.
       FD DF.
       01 DK-REC.
          05 DK-ID        PIC 9(6).
          05 DK-NAME      PIC X(20).
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X VALUE 'N'.
       01 WS-I   PIC 9(2).
       01 WS-TXN.
          05 WT-A        PIC 9(6).
          05 WT-B        PIC 9(6).
          05 WT-TAB OCCURS 3 TIMES.
             10 WT-C     PIC 9(6).
          05 WT-D-X      PIC X(6).
          05 WT-D REDEFINES WT-D-X PIC 9(6).
          05 FILLER      PIC X(24).
       01 WS-COPY.
          05 WC-A        PIC 9(6).
          05 WC-B        PIC 9(6).
          05 FILLER      PIC X(48).
       PROCEDURE DIVISION.
           OPEN INPUT TXNF AF BF CF DF
           PERFORM UNTIL WS-EOF = 'Y'
              READ TXNF INTO WS-TXN AT END MOVE 'Y' TO WS-EOF
              NOT AT END PERFORM 100-LOOKUP
              END-READ
           END-PERFORM
           GOBACK.
       100-LOOKUP.
           MOVE WT-A TO A-ID
           READ AF INVALID KEY DISPLAY 'NO A' END-READ
           MOVE WS-TXN TO WS-COPY
           MOVE WC-B TO B-ID
           READ BF INVALID KEY DISPLAY 'NO B' END-READ
           PERFORM VARYING WS-I FROM 1 BY 1 UNTIL WS-I > 3
              MOVE WT-C(WS-I) TO C-ID
              READ CF INVALID KEY DISPLAY 'NO C' END-READ
           END-PERFORM
           MOVE WT-D TO DK-ID
           READ DF INVALID KEY DISPLAY 'NO D' END-READ.
