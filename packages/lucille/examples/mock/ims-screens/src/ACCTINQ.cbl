       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACCTINQ.
      *----------------------------------------------------------------*
      * IMS MESSAGE PROCESSING PROGRAM FOR TRANSACTION ACCTINQ.        *
      * ENTER SHOWS AN ACCOUNT AND ITS LAST THREE TRANSACTIONS.        *
      * PF5 SENDS A DEPOSIT TO TRANSACTION ACCTDEP THROUGH THE         *
      * ALTERNATE PCB; PF3 SAYS GOODBYE.                               *
      *----------------------------------------------------------------*
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FUNC-GU                 PIC X(4) VALUE 'GU  '.
       01  FUNC-GNP                PIC X(4) VALUE 'GNP '.
       01  FUNC-ISRT               PIC X(4) VALUE 'ISRT'.
       01  FUNC-CHNG               PIC X(4) VALUE 'CHNG'.
       01  MOD-NAME                PIC X(8) VALUE 'ACCTOUT'.
       01  DEPOSIT-TRAN            PIC X(8) VALUE 'ACCTDEP'.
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
           05  TRANS-SEQ           PIC X(4).
           05  TRANS-DATE          PIC X(10).
           05  TRANS-AMOUNT        PIC 9(9).
           05  TRANS-MEMO          PIC X(17).
       01  IN-MSG.
           05  IN-LL               PIC S9(4) COMP.
           05  IN-ZZ               PIC S9(4) COMP.
           05  IN-TRAN             PIC X(8).
           05  IN-PFKEY            PIC X(8).
           05  IN-ACCTNO           PIC X(6).
           05  IN-AMOUNT           PIC 9(9).
       01  OUT-MSG.
           05  OUT-LL              PIC S9(4) COMP VALUE +251.
           05  OUT-ZZ              PIC S9(4) COMP VALUE +0.
           05  OUT-ACCTNO          PIC X(6).
           05  OUT-NAME            PIC X(30).
           05  OUT-BALANCE         PIC Z,ZZZ,ZZ9.99.
           05  OUT-TRAN            PIC X(40) OCCURS 3.
           05  OUT-MSG-TEXT        PIC X(79).
       01  DEPOSIT-MSG.
           05  DEP-LL              PIC S9(4) COMP VALUE +27.
           05  DEP-ZZ              PIC S9(4) COMP VALUE +0.
           05  DEP-TRAN            PIC X(8) VALUE 'ACCTDEP '.
           05  DEP-ACCTNO          PIC X(6).
           05  DEP-AMOUNT          PIC 9(9).
       01  WS-AMOUNT-EDIT          PIC ZZZ,ZZ9.99.
       01  WS-CENTS                PIC 9(7)V99.
       01  WS-INDEX                PIC 9.
       01  WS-FOUND                PIC X VALUE 'N'.
       LINKAGE SECTION.
       01  IO-PCB.
           05  IO-LTERM            PIC X(8).
           05  FILLER              PIC XX.
           05  IO-STATUS           PIC XX.
           05  FILLER              PIC X(20).
       01  ALT-PCB.
           05  ALT-DEST            PIC X(8).
           05  FILLER              PIC XX.
           05  ALT-STATUS          PIC XX.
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
           ENTRY 'DLITCBL' USING IO-PCB ALT-PCB ACCT-PCB.
       MAIN-LINE.
           PERFORM GET-MESSAGE
           PERFORM PROCESS-MESSAGE UNTIL IO-STATUS = 'QC'
           GOBACK.

       GET-MESSAGE.
           CALL 'CBLTDLI' USING FUNC-GU IO-PCB IN-MSG.

       PROCESS-MESSAGE.
           MOVE SPACES TO OUT-ACCTNO OUT-NAME OUT-MSG-TEXT
           MOVE SPACES TO OUT-TRAN (1) OUT-TRAN (2) OUT-TRAN (3)
           MOVE ZERO TO OUT-BALANCE
           EVALUATE IN-PFKEY
               WHEN 'EXIT'
                   MOVE ZERO TO OUT-BALANCE
                   MOVE 'GOODBYE' TO OUT-MSG-TEXT
               WHEN 'DEPOSIT'
                   PERFORM SEND-DEPOSIT
               WHEN OTHER
                   PERFORM SHOW-ACCOUNT
           END-EVALUATE
           CALL 'CBLTDLI' USING FUNC-ISRT IO-PCB OUT-MSG MOD-NAME
           PERFORM GET-MESSAGE.

       READ-ACCOUNT.
           MOVE 'N' TO WS-FOUND
           IF IN-ACCTNO = ZERO
               MOVE 'ENTER AN ACCOUNT NUMBER' TO OUT-MSG-TEXT
           ELSE
               MOVE IN-ACCTNO TO SSA-ACCTNO OUT-ACCTNO
               CALL 'CBLTDLI' USING FUNC-GU ACCT-PCB ACCOUNT-SEG
                   ACCOUNT-SSA
               IF ACCT-STATUS = SPACES
                   MOVE 'Y' TO WS-FOUND
                   MOVE ACCT-NAME TO OUT-NAME
                   COMPUTE WS-CENTS = ACCT-BALANCE / 100
                   MOVE WS-CENTS TO OUT-BALANCE
               ELSE
                   STRING 'ACCOUNT ' IN-ACCTNO ' NOT FOUND'
                       DELIMITED BY SIZE INTO OUT-MSG-TEXT
               END-IF
           END-IF.

       SHOW-ACCOUNT.
           PERFORM READ-ACCOUNT
           IF WS-FOUND = 'Y'
               MOVE 'ACCOUNT FOUND' TO OUT-MSG-TEXT
               CALL 'CBLTDLI' USING FUNC-GNP ACCT-PCB TRANS-SEG
                   TRANS-SSA
               PERFORM UNTIL ACCT-STATUS NOT = SPACES
                   MOVE OUT-TRAN (2) TO OUT-TRAN (1)
                   MOVE OUT-TRAN (3) TO OUT-TRAN (2)
                   COMPUTE WS-CENTS = TRANS-AMOUNT / 100
                   MOVE WS-CENTS TO WS-AMOUNT-EDIT
                   MOVE SPACES TO OUT-TRAN (3)
                   STRING TRANS-DATE ' ' TRANS-MEMO ' ' WS-AMOUNT-EDIT
                       DELIMITED BY SIZE INTO OUT-TRAN (3)
                   CALL 'CBLTDLI' USING FUNC-GNP ACCT-PCB TRANS-SEG
                       TRANS-SSA
               END-PERFORM
           END-IF.

       SEND-DEPOSIT.
           PERFORM READ-ACCOUNT
           IF WS-FOUND = 'Y'
               IF IN-AMOUNT = ZERO
                   MOVE 'ENTER A DEPOSIT AMOUNT' TO OUT-MSG-TEXT
               ELSE
                   MOVE IN-ACCTNO TO DEP-ACCTNO
                   MOVE IN-AMOUNT TO DEP-AMOUNT
                   CALL 'CBLTDLI' USING FUNC-CHNG ALT-PCB DEPOSIT-TRAN
                   CALL 'CBLTDLI' USING FUNC-ISRT ALT-PCB DEPOSIT-MSG
                   IF ALT-STATUS = SPACES
                       COMPUTE WS-CENTS = IN-AMOUNT / 100
                       MOVE WS-CENTS TO WS-AMOUNT-EDIT
                       STRING 'DEPOSIT OF ' WS-AMOUNT-EDIT
                           ' SENT FOR POSTING'
                           DELIMITED BY SIZE INTO OUT-MSG-TEXT
                   ELSE
                       STRING 'DEPOSIT NOT SENT, STATUS ' ALT-STATUS
                           DELIMITED BY SIZE INTO OUT-MSG-TEXT
                   END-IF
               END-IF
           END-IF.
