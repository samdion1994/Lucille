       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACCTDEP.
      *----------------------------------------------------------------*
      * IMS MESSAGE PROCESSING PROGRAM FOR TRANSACTION ACCTDEP.        *
      * ACCTINQ SENDS IT A DEPOSIT: IT ADDS THE AMOUNT TO THE          *
      * ACCOUNT'S BALANCE AND INSERTS A TRANSACTION SEGMENT UNDER IT.  *
      * IT ANSWERS NO TERMINAL. A DEPOSIT OVER 10,000.00 IS REFUSED    *
      * LATE, AFTER THE REPL, WITH ABEND U1001: IMS BACKS THE NEW      *
      * BALANCE OUT.                                                   *
      *----------------------------------------------------------------*
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FUNC-GU                 PIC X(4) VALUE 'GU  '.
       01  FUNC-GHU                PIC X(4) VALUE 'GHU '.
       01  FUNC-GNP                PIC X(4) VALUE 'GNP '.
       01  FUNC-REPL               PIC X(4) VALUE 'REPL'.
       01  FUNC-ISRT               PIC X(4) VALUE 'ISRT'.
       01  ACCOUNT-SSA.
           05  FILLER              PIC X(9)  VALUE 'ACCOUNT ('.
           05  FILLER              PIC X(10) VALUE 'ACCTNO  = '.
           05  SSA-ACCTNO          PIC X(6).
           05  FILLER              PIC X     VALUE ')'.
       01  TRANS-SSA               PIC X(9)  VALUE 'TRANS    '.
       01  ACCOUNT-SEG.
           05  ACCT-NUMBER         PIC X(6).
           05  ACCT-NAME           PIC X(30).
           05  ACCT-PHONE          PIC X(12).
           05  ACCT-BALANCE        PIC 9(9).
           05  FILLER              PIC X(3).
       01  TRANS-SEG.
           05  TRANS-SEQ           PIC 9(4).
           05  TRANS-DATE          PIC X(10).
           05  TRANS-AMOUNT        PIC 9(9).
           05  TRANS-MEMO          PIC X(17).
       01  IN-MSG.
           05  IN-LL               PIC S9(4) COMP.
           05  IN-ZZ               PIC S9(4) COMP.
           05  IN-TRAN             PIC X(8).
           05  IN-ACCTNO           PIC X(6).
           05  IN-AMOUNT           PIC 9(9).
       01  WS-LAST-SEQ             PIC 9(4).
       01  ABEND-CODE              PIC S9(9) BINARY VALUE 1001.
       01  ABEND-TIMING            PIC S9(9) BINARY VALUE 0.
       01  WS-TODAY                PIC X(21).
       LINKAGE SECTION.
       01  IO-PCB.
           05  IO-LTERM            PIC X(8).
           05  FILLER              PIC XX.
           05  IO-STATUS           PIC XX.
           05  FILLER              PIC X(20).
       01  ACCT-PCB.
           05  ACCT-DBD            PIC X(8).
           05  ACCT-LEVEL          PIC XX.
           05  ACCT-STATUS         PIC XX.
           05  ACCT-PROCOPT        PIC X(4).
           05  FILLER              PIC S9(5) COMP.
           05  ACCT-SEGNAME        PIC X(8).
           05  ACCT-KEYLEN         PIC S9(5) COMP.
           05  ACCT-NSEG           PIC S9(5) COMP.
           05  ACCT-KEYFB          PIC X(10).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING IO-PCB ACCT-PCB.
       MAIN-LINE.
           CALL 'CBLTDLI' USING FUNC-GU IO-PCB IN-MSG
           PERFORM POST-DEPOSIT UNTIL IO-STATUS = 'QC'
           GOBACK.

       POST-DEPOSIT.
           MOVE IN-ACCTNO TO SSA-ACCTNO
           MOVE ZERO TO WS-LAST-SEQ
           CALL 'CBLTDLI' USING FUNC-GU ACCT-PCB ACCOUNT-SEG ACCOUNT-SSA
           IF ACCT-STATUS = SPACES
               CALL 'CBLTDLI' USING FUNC-GNP ACCT-PCB TRANS-SEG
                   TRANS-SSA
               PERFORM UNTIL ACCT-STATUS NOT = SPACES
                   MOVE TRANS-SEQ TO WS-LAST-SEQ
                   CALL 'CBLTDLI' USING FUNC-GNP ACCT-PCB TRANS-SEG
                       TRANS-SSA
               END-PERFORM
               CALL 'CBLTDLI' USING FUNC-GHU ACCT-PCB ACCOUNT-SEG
                   ACCOUNT-SSA
      *        A BALANCE THAT WOULD NOT FIT IS NEVER WRITTEN.
               IF ACCT-BALANCE + IN-AMOUNT > 999999999
                   IF IN-AMOUNT > 1000000
                       CALL 'CEE3ABD' USING ABEND-CODE ABEND-TIMING
                   END-IF
                   CALL 'CBLTDLI' USING FUNC-GU IO-PCB IN-MSG
                   EXIT PARAGRAPH
               END-IF
               ADD IN-AMOUNT TO ACCT-BALANCE
               CALL 'CBLTDLI' USING FUNC-REPL ACCT-PCB ACCOUNT-SEG
               IF IN-AMOUNT > 1000000
                   CALL 'CEE3ABD' USING ABEND-CODE ABEND-TIMING
               END-IF
               MOVE FUNCTION CURRENT-DATE TO WS-TODAY
               ADD 1 TO WS-LAST-SEQ GIVING TRANS-SEQ
               STRING WS-TODAY (1:4) '-' WS-TODAY (5:2) '-'
                   WS-TODAY (7:2) DELIMITED BY SIZE INTO TRANS-DATE
               MOVE IN-AMOUNT TO TRANS-AMOUNT
               MOVE 'DEPOSIT' TO TRANS-MEMO
               CALL 'CBLTDLI' USING FUNC-ISRT ACCT-PCB TRANS-SEG
                   ACCOUNT-SSA TRANS-SSA
           END-IF
           CALL 'CBLTDLI' USING FUNC-GU IO-PCB IN-MSG.
