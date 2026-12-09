       IDENTIFICATION DIVISION.
       PROGRAM-ID. IMST.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  F-GU     PIC X(4) VALUE 'GU  '.
       01  F-GN     PIC X(4) VALUE 'GN  '.
       01  F-GNP    PIC X(4) VALUE 'GNP '.
       01  F-GHU    PIC X(4) VALUE 'GHU '.
       01  F-ISRT   PIC X(4) VALUE 'ISRT'.
       01  F-REPL   PIC X(4) VALUE 'REPL'.
       01  F-DLET   PIC X(4) VALUE 'DLET'.
       01  MOD-NAME PIC X(8) VALUE 'ACCTOUT'.
       01  SSA-Q.
           05  FILLER  PIC X(9)  VALUE 'ACCOUNT ('.
           05  SSA-FLD PIC X(8)  VALUE 'ACCTNO  '.
           05  SSA-OP  PIC XX    VALUE '= '.
           05  SSA-VAL PIC X(6).
           05  FILLER  PIC X     VALUE ')'.
       01  SSA-BAD   PIC X(23) VALUE 'ACCOUNT (ACCTNO =100001)'.
       01  SSA-AND.
           05  FILLER  PIC X(9)  VALUE 'ACCOUNT ('.
           05  FILLER  PIC X(16) VALUE 'ACCTNO  >=100001'.
           05  FILLER  PIC X     VALUE '*'.
           05  FILLER  PIC X(10) VALUE 'NAME    = '.
           05  FILLER  PIC X(30) VALUE 'CAROL NGUYEN'.
           05  FILLER  PIC X     VALUE ')'.
       01  SSA-TQ.
           05  FILLER  PIC X(9)  VALUE 'TRANS   ('.
           05  FILLER  PIC X(10) VALUE 'TRANSEQ = '.
           05  SSA-TSEQ PIC X(4).
           05  FILLER  PIC X     VALUE ')'.
       01  SSA-ACC   PIC X(9) VALUE 'ACCOUNT  '.
       01  SSA-TR    PIC X(9) VALUE 'TRANS    '.
       01  ACCOUNT-SEG.
           05  ACCT-NUMBER         PIC X(6).
           05  ACCT-NAME           PIC X(30).
           05  FILLER              PIC X(24).
       01  TRANS-SEG.
           05  TRANS-SEQ           PIC X(4).
           05  TRANS-REST          PIC X(36).
       01  IN-MSG.
           05  IN-LL               PIC S9(4) COMP.
           05  IN-ZZ               PIC S9(4) COMP.
           05  IN-TRAN             PIC X(8).
           05  IN-PFKEY            PIC X(8).
           05  IN-CMD              PIC 9(6).
           05  IN-AMOUNT           PIC 9(9).
       01  OUT-MSG.
           05  OUT-LL              PIC S9(4) COMP VALUE +251.
           05  OUT-ZZ              PIC S9(4) COMP VALUE +0.
           05  OUT-ACCTNO          PIC X(6).
           05  OUT-NAME            PIC X(30).
           05  OUT-BALANCE         PIC X(12).
           05  OUT-TRAN            PIC X(40) OCCURS 3.
           05  OUT-TEXT            PIC X(79).
       01  WS-N     PIC 9(4).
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
       01  DB-PCB.
           05  DB-DBD              PIC X(8).
           05  DB-LEVEL            PIC XX.
           05  DB-STATUS           PIC XX.
           05  DB-PROCOPT          PIC X(4).
           05  FILLER              PIC S9(5) COMP.
           05  DB-SEGNAME          PIC X(8).
           05  DB-KEYLEN           PIC S9(5) COMP.
           05  DB-NSEG             PIC S9(5) COMP.
           05  DB-KEYFB            PIC X(10).
       PROCEDURE DIVISION.
           ENTRY 'DLITCBL' USING IO-PCB ALT-PCB DB-PCB.
       MAIN-LINE.
           CALL 'CBLTDLI' USING F-GU IO-PCB IN-MSG
           PERFORM UNTIL IO-STATUS = 'QC'
               MOVE SPACES TO OUT-ACCTNO OUT-NAME OUT-BALANCE OUT-TEXT
               MOVE SPACES TO OUT-TRAN(1) OUT-TRAN(2) OUT-TRAN(3)
               PERFORM DO-CMD
               CALL 'CBLTDLI' USING F-ISRT IO-PCB OUT-MSG MOD-NAME
               CALL 'CBLTDLI' USING F-GU IO-PCB IN-MSG
           END-PERFORM
           GOBACK.

       DO-CMD.
           EVALUATE IN-CMD
             WHEN 1
               MOVE '>=' TO SSA-OP  MOVE '100002' TO SSA-VAL
               CALL 'CBLTDLI' USING F-GU DB-PCB ACCOUNT-SEG SSA-Q
               STRING 'C1 ' DB-STATUS ' ' ACCT-NUMBER
                   DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 2
               MOVE '= ' TO SSA-OP  MOVE '100001' TO SSA-VAL
               CALL 'CBLTDLI' USING F-GHU DB-PCB ACCOUNT-SEG SSA-Q
               MOVE '100009' TO ACCT-NUMBER
               CALL 'CBLTDLI' USING F-REPL DB-PCB ACCOUNT-SEG
               STRING 'C2 ' DB-STATUS DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 3
               MOVE '= ' TO SSA-OP  MOVE '100001' TO SSA-VAL
               CALL 'CBLTDLI' USING F-GHU DB-PCB ACCOUNT-SEG SSA-Q
               CALL 'CBLTDLI' USING F-GN DB-PCB TRANS-SEG
               MOVE 'X' TO TRANS-REST
               CALL 'CBLTDLI' USING F-REPL DB-PCB TRANS-SEG
               STRING 'C3 ' DB-STATUS DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 4
               MOVE '= ' TO SSA-OP  MOVE '100001' TO SSA-VAL
               CALL 'CBLTDLI' USING F-GU DB-PCB ACCOUNT-SEG SSA-Q
               CALL 'CBLTDLI' USING F-DLET DB-PCB ACCOUNT-SEG
               STRING 'C4 ' DB-STATUS DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 5
               CALL 'CBLTDLI' USING F-GU DB-PCB ACCOUNT-SEG SSA-BAD
               STRING 'C5 ' DB-STATUS ' ' ACCT-NUMBER
                   DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 6
               CALL 'CBLTDLI' USING F-GU DB-PCB ACCOUNT-SEG SSA-AND
               STRING 'C6 ' DB-STATUS ' ' ACCT-NUMBER
                   DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 7
               MOVE '= ' TO SSA-OP  MOVE '100001' TO SSA-VAL
               MOVE '0002' TO SSA-TSEQ
               CALL 'CBLTDLI' USING F-GU DB-PCB TRANS-SEG SSA-Q SSA-TQ
               MOVE DB-KEYLEN TO WS-N
               STRING 'C7 ' DB-STATUS ' ' DB-LEVEL ' ' DB-SEGNAME
                   ' ' WS-N ' ' DB-KEYFB
                   DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 8
               MOVE '= ' TO SSA-OP  MOVE '100001' TO SSA-VAL
               CALL 'CBLTDLI' USING F-GHU DB-PCB ACCOUNT-SEG SSA-Q
               MOVE '0009' TO TRANS-SEQ
               MOVE 'NEW' TO TRANS-REST
               CALL 'CBLTDLI' USING F-ISRT DB-PCB TRANS-SEG SSA-TR
               MOVE 'CHANGED NAME' TO ACCT-NAME
               CALL 'CBLTDLI' USING F-REPL DB-PCB ACCOUNT-SEG
               STRING 'C8 ' DB-STATUS DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 9
               MOVE IN-LL TO WS-N
               STRING 'C9 LL=' WS-N DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 10
               MOVE '= ' TO SSA-OP  MOVE '999999' TO SSA-VAL
               MOVE '0001' TO TRANS-SEQ
               CALL 'CBLTDLI' USING F-ISRT DB-PCB TRANS-SEG SSA-Q
                   SSA-TR
               STRING 'C10 ' DB-STATUS DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 11
               MOVE '> ' TO SSA-OP  MOVE '100003' TO SSA-VAL
               CALL 'CBLTDLI' USING F-GN DB-PCB ACCOUNT-SEG SSA-Q
               STRING 'C11 ' DB-STATUS DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 12
               MOVE '= ' TO SSA-OP  MOVE '100002' TO SSA-VAL
               CALL 'CBLTDLI' USING F-GU DB-PCB ACCOUNT-SEG SSA-Q
               CALL 'CBLTDLI' USING F-GNP DB-PCB TRANS-SEG
               CALL 'CBLTDLI' USING F-GNP DB-PCB TRANS-SEG
               STRING 'C12 ' DB-STATUS DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 13
               MOVE 'ACCTNUM ' TO SSA-FLD
               MOVE '= ' TO SSA-OP  MOVE '100002' TO SSA-VAL
               CALL 'CBLTDLI' USING F-GU DB-PCB ACCOUNT-SEG SSA-Q
               STRING 'C13 ' DB-STATUS DELIMITED BY SIZE INTO OUT-TEXT
             WHEN 14
               MOVE '= ' TO SSA-OP  MOVE '100003' TO SSA-VAL
               CALL 'CBLTDLI' USING F-GU DB-PCB ACCOUNT-SEG SSA-Q
               CALL 'CBLTDLI' USING F-GNP DB-PCB TRANS-SEG
               STRING 'C14 ' DB-STATUS DELIMITED BY SIZE INTO OUT-TEXT
           END-EVALUATE.
