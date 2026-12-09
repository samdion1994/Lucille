       IDENTIFICATION DIVISION.
       PROGRAM-ID. BATCH1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT TRAN-FILE ASSIGN TO TRANIN
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-TRAN-STAT.
           SELECT MAST-FILE ASSIGN TO MASTER
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS MAST-KEY
               FILE STATUS IS WS-MAST-STAT.
           SELECT RPT-FILE ASSIGN TO RPTOUT
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-RPT-STAT.
       DATA DIVISION.
       FILE SECTION.
       FD  TRAN-FILE.
       01  TRAN-REC.
           05 TRAN-KEY        PIC X(6).
           05 TRAN-CODE       PIC X.
           05 TRAN-AMT        PIC S9(7)V99 COMP-3.
       FD  MAST-FILE.
       01  MAST-REC.
           05 MAST-KEY        PIC X(6).
           05 MAST-NAME       PIC X(10).
           05 MAST-BAL        PIC S9(9)V99 COMP-3.
       FD  RPT-FILE.
       01  RPT-REC            PIC X(40).
       WORKING-STORAGE SECTION.
       01  WS-TRAN-STAT       PIC XX.
       01  WS-MAST-STAT       PIC XX.
       01  WS-RPT-STAT        PIC XX.
       01  WS-EOF             PIC X VALUE 'N'.
           88 END-OF-TRAN     VALUE 'Y'.
       01  WS-COUNTS.
           05 WS-READ-CNT     PIC 9(5) VALUE 0.
           05 WS-UPD-CNT      PIC 9(5) VALUE 0.
           05 WS-ADD-CNT      PIC 9(5) VALUE 0.
           05 WS-ERR-CNT      PIC 9(5) VALUE 0.
       01  WS-TRAN.
           05 WS-T-KEY        PIC X(6).
           05 WS-T-CODE       PIC X.
           05 WS-T-AMT        PIC S9(7)V99 COMP-3.
       01  WS-LINE.
           05 WS-L-KEY        PIC X(6).
           05 FILLER          PIC X VALUE SPACE.
           05 WS-L-MSG        PIC X(10).
           05 FILLER          PIC X VALUE SPACE.
           05 WS-L-BAL        PIC -(9)9.99.
       PROCEDURE DIVISION.
       0000-MAIN.
           PERFORM 1000-OPEN
           PERFORM 2000-PROCESS UNTIL END-OF-TRAN
           PERFORM 9000-CLOSE
           GOBACK.
       1000-OPEN.
           OPEN INPUT TRAN-FILE
           OPEN I-O MAST-FILE
           OPEN OUTPUT RPT-FILE
           IF WS-MAST-STAT NOT = '00'
              DISPLAY 'MASTER OPEN ' WS-MAST-STAT
              MOVE 'Y' TO WS-EOF
           END-IF.
       2000-PROCESS.
           READ TRAN-FILE INTO WS-TRAN
               AT END MOVE 'Y' TO WS-EOF
               NOT AT END PERFORM 3000-APPLY
           END-READ.
       3000-APPLY.
           ADD 1 TO WS-READ-CNT
           MOVE WS-T-KEY TO MAST-KEY
           READ MAST-FILE KEY IS MAST-KEY
               INVALID KEY PERFORM 3100-ADD
               NOT INVALID KEY PERFORM 3200-UPDATE
           END-READ.
       3100-ADD.
           IF WS-T-CODE = 'A'
              MOVE WS-T-KEY TO MAST-KEY
              MOVE 'NEW' TO MAST-NAME
              MOVE WS-T-AMT TO MAST-BAL
              WRITE MAST-REC
                 INVALID KEY ADD 1 TO WS-ERR-CNT
                 NOT INVALID KEY ADD 1 TO WS-ADD-CNT
              END-WRITE
              MOVE 'ADDED' TO WS-L-MSG
           ELSE
              ADD 1 TO WS-ERR-CNT
              MOVE 'NOT FOUND' TO WS-L-MSG
           END-IF
           PERFORM 4000-REPORT.
       3200-UPDATE.
           ADD WS-T-AMT TO MAST-BAL
           REWRITE MAST-REC
              INVALID KEY ADD 1 TO WS-ERR-CNT
           END-REWRITE
           ADD 1 TO WS-UPD-CNT
           MOVE 'UPDATED' TO WS-L-MSG
           PERFORM 4000-REPORT.
       4000-REPORT.
           MOVE WS-T-KEY TO WS-L-KEY
           MOVE MAST-BAL TO WS-L-BAL
           WRITE RPT-REC FROM WS-LINE.
       9000-CLOSE.
           CLOSE TRAN-FILE MAST-FILE RPT-FILE.
