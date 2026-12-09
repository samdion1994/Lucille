       IDENTIFICATION DIVISION.
       PROGRAM-ID. CUSTDL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  DLI-GU             PIC X(4) VALUE 'GU  '.
       01  DLI-GN             PIC X(4) VALUE 'GN  '.
       01  CUST-SSA           PIC X(9) VALUE 'CUSTOMER '.
       01  CUST-SEG.
           05 CUST-ID         PIC X(6).
           05 CUST-BAL        PIC S9(7)V99 COMP-3.
       01  WS-COUNT           PIC 9(3) VALUE 0.
       01  WS-TOTAL           PIC S9(9)V99 VALUE 0.
       LINKAGE SECTION.
       01  DB-PCB.
           05 DBD-NAME        PIC X(8).
           05 SEG-LEVEL       PIC XX.
           05 DB-STATUS       PIC XX.
           05 FILLER          PIC X(20).
       PROCEDURE DIVISION USING DB-PCB.
       MAIN-PARA.
           CALL 'DBIO' USING DB-PCB DLI-GU CUST-SEG CUST-SSA
           PERFORM UNTIL DB-STATUS NOT = SPACES
              ADD 1 TO WS-COUNT
              ADD CUST-BAL TO WS-TOTAL
              CALL 'DBIO' USING DB-PCB DLI-GN CUST-SEG CUST-SSA
           END-PERFORM
           GOBACK.
