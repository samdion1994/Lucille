       IDENTIFICATION DIVISION.
       PROGRAM-ID. RF2.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT LOG-FILE ASSIGN TO LOGFILE
               ORGANIZATION IS LINE SEQUENTIAL
               FILE STATUS IS WS-LOG-STAT.
           SELECT OPTIONAL OPT-FILE ASSIGN TO OPTFILE
               ORGANIZATION IS LINE SEQUENTIAL
               FILE STATUS IS WS-OPT-STAT.
           SELECT KS ASSIGN TO KSDS
               ORGANIZATION IS INDEXED
               ACCESS MODE IS DYNAMIC
               RECORD KEY IS KS-KEY
               ALTERNATE RECORD KEY IS KS-NAME WITH DUPLICATES
               FILE STATUS IS WS-KS-STAT.
       DATA DIVISION.
       FILE SECTION.
       FD  LOG-FILE.
       01  LOG-REC            PIC X(20).
       FD  OPT-FILE.
       01  OPT-REC            PIC X(20).
       FD  KS.
       01  KS-REC.
           05 KS-KEY          PIC X(3).
           05 KS-NAME         PIC X(5).
           05 KS-AMT          PIC 9(3).
       WORKING-STORAGE SECTION.
       01  WS-LOG-STAT        PIC XX.
       01  WS-OPT-STAT        PIC XX.
       01  WS-KS-STAT         PIC XX.
       01  WS-CNT             PIC 9(3) VALUE 0.
       01  WS-EOF             PIC X VALUE 'N'.
       01  WS-NAMES           PIC X(40) VALUE SPACES.
       01  WS-PTR             PIC 9(3) VALUE 1.
       PROCEDURE DIVISION.
       APPEND-PARA.
           OPEN EXTEND LOG-FILE
           MOVE WS-LOG-STAT TO WS-NAMES
           MOVE 'ENTRY' TO LOG-REC
           WRITE LOG-REC
           DISPLAY "EXT-STAT " WS-LOG-STAT
           CLOSE LOG-FILE.
       COUNT-PARA.
           MOVE 0 TO WS-CNT
           MOVE 'N' TO WS-EOF
           OPEN INPUT LOG-FILE
           PERFORM UNTIL WS-EOF = 'Y'
              READ LOG-FILE
                 AT END MOVE 'Y' TO WS-EOF
                 NOT AT END ADD 1 TO WS-CNT
              END-READ
           END-PERFORM
           DISPLAY "EXT-STAT " WS-LOG-STAT
           CLOSE LOG-FILE.
       OPT-PARA.
           OPEN INPUT OPT-FILE
           READ OPT-FILE
              AT END MOVE 'Y' TO WS-EOF
           END-READ
           CLOSE OPT-FILE.
       ALT-PARA.
           OPEN INPUT KS
           MOVE 'SMITH' TO KS-NAME
           START KS KEY IS = KS-NAME
              INVALID KEY MOVE 'Y' TO WS-EOF
           END-START
           PERFORM UNTIL WS-EOF = 'Y'
              READ KS NEXT
                 AT END MOVE 'Y' TO WS-EOF
                 NOT AT END
                    IF KS-NAME NOT = 'SMITH'
                       MOVE 'Y' TO WS-EOF
                    ELSE
                       STRING KS-KEY DELIMITED BY SIZE
                          INTO WS-NAMES WITH POINTER WS-PTR
                    END-IF
              END-READ
           END-PERFORM
           CLOSE KS.
