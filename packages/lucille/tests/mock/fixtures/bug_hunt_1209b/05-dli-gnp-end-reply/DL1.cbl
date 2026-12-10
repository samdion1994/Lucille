       IDENTIFICATION DIVISION.
       PROGRAM-ID. DL1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FN-GU              PIC X(4) VALUE 'GU  '.
       01  FN-GN              PIC X(4) VALUE 'GN  '.
       01  FN-GNP             PIC X(4) VALUE 'GNP '.
       01  FN-REPL            PIC X(4) VALUE 'REPL'.
       01  FN-GHU             PIC X(4) VALUE 'GHU '.
       01  CUST-SSA-U         PIC X(9) VALUE 'CUSTOMER '.
       01  ORD-SSA-U          PIC X(9) VALUE 'ORDER    '.
       01  CUST-SEG.
           05 CUST-ID         PIC X(6).
           05 CUST-BAL        PIC S9(7)V99 COMP-3.
       01  ORD-SEG.
           05 ORD-ID          PIC X(6).
           05 ORD-AMT         PIC S9(7)V99 COMP-3.
       01  WS-CUSTS           PIC 9(3) VALUE 0.
       01  WS-ORDS            PIC 9(3) VALUE 0.
       01  WS-TOTAL           PIC S9(9)V99 VALUE 0.
       01  WS-ERR             PIC X VALUE 'N'.
       LINKAGE SECTION.
       01  DB-PCB.
           05 DBD-NAME        PIC X(8).
           05 SEG-LEVEL       PIC XX.
           05 DB-STATUS       PIC XX.
           05 FILLER          PIC X(20).
       PROCEDURE DIVISION.
       ENTRY 'DLITCBL' USING DB-PCB.
       MAIN-PARA.
           CALL 'CBLTDLI' USING FN-GN DB-PCB CUST-SEG CUST-SSA-U
           PERFORM UNTIL DB-STATUS = 'GB' OR WS-ERR = 'Y'
              EVALUATE DB-STATUS
                 WHEN SPACES
                    ADD 1 TO WS-CUSTS
                    PERFORM 2000-ORDERS
                 WHEN OTHER
                    MOVE 'Y' TO WS-ERR
              END-EVALUATE
              CALL 'CBLTDLI' USING FN-GN DB-PCB CUST-SEG CUST-SSA-U
           END-PERFORM
           GOBACK.
       2000-ORDERS.
           CALL 'CBLTDLI' USING FN-GNP DB-PCB ORD-SEG ORD-SSA-U
           PERFORM UNTIL DB-STATUS NOT = SPACES
              ADD 1 TO WS-ORDS
              ADD ORD-AMT TO WS-TOTAL
              CALL 'CBLTDLI' USING FN-GNP DB-PCB ORD-SEG ORD-SSA-U
           END-PERFORM
           IF DB-STATUS NOT = 'GE'
              MOVE 'Y' TO WS-ERR
           END-IF.
