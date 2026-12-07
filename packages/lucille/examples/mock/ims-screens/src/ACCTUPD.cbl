       IDENTIFICATION DIVISION.
       PROGRAM-ID. ACCTUPD.
      *----------------------------------------------------------------*
      * IMS CONVERSATIONAL PROGRAM FOR TRANSACTION ACCTUPD.            *
      * STEP 1 ASKS FOR AN ACCOUNT, STEP 2 SHOWS ITS NAME AND PHONE    *
      * AND REPLACES WHAT THE USER CHANGED. THE STEP AND THE ACCOUNT   *
      * TRAVEL IN THE SPA. PF3 ENDS THE CONVERSATION.                  *
      *----------------------------------------------------------------*
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FUNC-GU                 PIC X(4) VALUE 'GU  '.
       01  FUNC-GN                 PIC X(4) VALUE 'GN  '.
       01  FUNC-GHU                PIC X(4) VALUE 'GHU '.
       01  FUNC-REPL               PIC X(4) VALUE 'REPL'.
       01  FUNC-ISRT               PIC X(4) VALUE 'ISRT'.
       01  MOD-NAME                PIC X(8) VALUE 'UPDOUT'.
       01  ACCOUNT-SSA.
           05  FILLER              PIC X(9)  VALUE 'ACCOUNT ('.
           05  FILLER              PIC X(10) VALUE 'ACCTNO  = '.
           05  SSA-ACCTNO          PIC X(6).
           05  FILLER              PIC X     VALUE ')'.
       01  ACCOUNT-SEG.
           05  ACCT-NUMBER         PIC X(6).
           05  ACCT-NAME           PIC X(30).
           05  ACCT-PHONE          PIC X(12).
           05  ACCT-BALANCE        PIC 9(9).
           05  FILLER              PIC X(3).
       01  SPA.
           05  SPA-LL              PIC S9(4) COMP.
           05  SPA-ZZ              PIC X(4).
           05  SPA-TRAN            PIC X(8).
           05  SPA-STEP            PIC X.
           05  SPA-ACCTNO          PIC X(6).
           05  FILLER              PIC X(59).
       01  IN-MSG.
           05  IN-LL               PIC S9(4) COMP.
           05  IN-ZZ               PIC S9(4) COMP.
           05  IN-TRAN             PIC X(8).
           05  IN-PFKEY            PIC X(8).
           05  IN-ACCTNO           PIC X(6).
           05  IN-NAME             PIC X(30).
           05  IN-PHONE            PIC X(12).
       01  OUT-MSG.
           05  OUT-LL              PIC S9(4) COMP VALUE +131.
           05  OUT-ZZ              PIC S9(4) COMP VALUE +0.
           05  OUT-ACCTNO          PIC X(6).
           05  OUT-NAME            PIC X(30).
           05  OUT-PHONE           PIC X(12).
           05  OUT-MSG-TEXT        PIC X(79).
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
           CALL 'CBLTDLI' USING FUNC-GU IO-PCB SPA
           PERFORM CONVERSE UNTIL IO-STATUS = 'QC'
           GOBACK.

       CONVERSE.
           CALL 'CBLTDLI' USING FUNC-GN IO-PCB IN-MSG
           MOVE SPACES TO OUT-ACCTNO OUT-NAME OUT-PHONE OUT-MSG-TEXT
           EVALUATE TRUE
               WHEN IN-PFKEY = 'END'
                   MOVE SPACES TO SPA-TRAN
                   MOVE 'UPDATE ENDED' TO OUT-MSG-TEXT
               WHEN SPA-STEP = '2'
                   PERFORM UPDATE-ACCOUNT
               WHEN SPA-STEP = '1'
                   PERFORM SHOW-ACCOUNT
               WHEN OTHER
                   MOVE '1' TO SPA-STEP
                   MOVE 'ENTER AN ACCOUNT NUMBER' TO OUT-MSG-TEXT
           END-EVALUATE
           CALL 'CBLTDLI' USING FUNC-ISRT IO-PCB SPA
           CALL 'CBLTDLI' USING FUNC-ISRT IO-PCB OUT-MSG MOD-NAME
           CALL 'CBLTDLI' USING FUNC-GU IO-PCB SPA.

       SHOW-ACCOUNT.
           MOVE IN-ACCTNO TO SSA-ACCTNO
           CALL 'CBLTDLI' USING FUNC-GU ACCT-PCB ACCOUNT-SEG ACCOUNT-SSA
           IF ACCT-STATUS = SPACES
               MOVE '2' TO SPA-STEP
               MOVE IN-ACCTNO TO SPA-ACCTNO OUT-ACCTNO
               MOVE ACCT-NAME TO OUT-NAME
               MOVE ACCT-PHONE TO OUT-PHONE
               MOVE 'CHANGE THE NAME OR PHONE AND PRESS ENTER'
                   TO OUT-MSG-TEXT
           ELSE
               STRING 'ACCOUNT ' IN-ACCTNO ' NOT FOUND'
                   DELIMITED BY SIZE INTO OUT-MSG-TEXT
           END-IF.

       UPDATE-ACCOUNT.
           MOVE SPA-ACCTNO TO SSA-ACCTNO OUT-ACCTNO
           CALL 'CBLTDLI' USING FUNC-GHU ACCT-PCB ACCOUNT-SEG
               ACCOUNT-SSA
           IF IN-NAME NOT = SPACES
               MOVE IN-NAME TO ACCT-NAME
           END-IF
           IF IN-PHONE NOT = SPACES
               MOVE IN-PHONE TO ACCT-PHONE
           END-IF
           CALL 'CBLTDLI' USING FUNC-REPL ACCT-PCB ACCOUNT-SEG
           MOVE ACCT-NAME TO OUT-NAME
           MOVE ACCT-PHONE TO OUT-PHONE
           MOVE '1' TO SPA-STEP
           STRING 'ACCOUNT ' SPA-ACCTNO
               ' UPDATED. ENTER ANOTHER ACCOUNT'
               DELIMITED BY SIZE INTO OUT-MSG-TEXT.
