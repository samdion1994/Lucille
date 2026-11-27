       IDENTIFICATION DIVISION.
       PROGRAM-ID. CUSTEXT.
      * NITEXT step EXTRACT: copies the customers whose balance is over
      * the limit kept in DB2 to CUSTOUT, after asking RISKCHK (a
      * program with no source here) whether to hold each one.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT CUST-IN ASSIGN TO CUSTIN
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-IN-STATUS.
           SELECT CUST-OUT ASSIGN TO UT-S-CUSTOUT
               ORGANIZATION IS SEQUENTIAL.
       DATA DIVISION.
       FILE SECTION.
       FD  CUST-IN
           RECORDING MODE IS F.
       01  CUST-IN-REC.
           05  CI-ID              PIC 9(5).
           05  CI-NAME            PIC X(10).
           05  CI-BALANCE         PIC 9(5).
       FD  CUST-OUT
           RECORDING MODE IS F.
       01  CUST-OUT-REC           PIC X(20).
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  WS-IN-STATUS           PIC XX VALUE "00".
       01  WS-EOF                 PIC X VALUE "N".
       01  WS-LIMIT               PIC 9(5) VALUE 0.
       01  WS-HOLD                PIC X VALUE "N".
       01  WS-KEPT                PIC 9(5) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL
               SELECT LIMIT_AMT
                 INTO :WS-LIMIT
                 FROM CUST_LIMITS
                WHERE REGION = 'ALL'
           END-EXEC
           IF SQLCODE NOT = 0
               MOVE 16 TO RETURN-CODE
               GOBACK
           END-IF
           OPEN INPUT CUST-IN
           IF WS-IN-STATUS NOT = "00"
               MOVE 12 TO RETURN-CODE
               GOBACK
           END-IF
           OPEN OUTPUT CUST-OUT
           PERFORM READ-PARA
           PERFORM UNTIL WS-EOF = "Y"
               IF CI-BALANCE > WS-LIMIT
                   CALL "RISKCHK" USING BY CONTENT CI-ID
                                         BY REFERENCE WS-HOLD
                   IF WS-HOLD NOT = "Y"
                       MOVE CUST-IN-REC TO CUST-OUT-REC
                       WRITE CUST-OUT-REC
                       ADD 1 TO WS-KEPT
                   END-IF
               END-IF
               PERFORM READ-PARA
           END-PERFORM
           CLOSE CUST-IN CUST-OUT
           IF WS-KEPT = 0
               MOVE 4 TO RETURN-CODE
           END-IF
           GOBACK.
       READ-PARA.
           READ CUST-IN
               AT END MOVE "Y" TO WS-EOF
           END-READ.
