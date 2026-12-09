       IDENTIFICATION DIVISION.
       PROGRAM-ID. BATCH2.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE
               ORGANIZATION IS SEQUENTIAL.
           SELECT KS-FILE ASSIGN TO KSFILE
               ORGANIZATION IS INDEXED
               ACCESS MODE IS RANDOM
               RECORD KEY IS KS-KEY.
           SELECT OUT-FILE ASSIGN TO OUTFILE
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-OUT-STAT.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05 IN-KEY          PIC X(4).
           05 IN-AMT          PIC 9(5).
       FD  KS-FILE.
       01  KS-REC.
           05 KS-KEY          PIC X(4).
           05 KS-DESC         PIC X(8).
       FD  OUT-FILE.
       01  OUT-REC            PIC X(20).
       WORKING-STORAGE SECTION.
       01  WS-OUT-STAT        PIC XX.
       01  WS-EOF             PIC X VALUE 'N'.
       01  WS-IN.
           05 WS-IN-KEY       PIC X(4).
           05 WS-IN-AMT       PIC 9(5).
       01  WS-TOTAL           PIC 9(7) VALUE 0.
       01  WS-FD-TOTAL        PIC 9(7) VALUE 0.
       01  WS-READS           PIC 9(3) VALUE 0.
       01  WS-NOTFOUND        PIC 9(3) VALUE 0.
       01  WS-FOUND           PIC 9(3) VALUE 0.
       01  WS-DUPS            PIC 9(3) VALUE 0.
       01  WS-LAST-DESC       PIC X(8).
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE
           PERFORM UNTIL WS-EOF = 'Y'
              READ IN-FILE INTO WS-IN
                 AT END MOVE 'Y' TO WS-EOF
                 NOT AT END
                    ADD 1 TO WS-READS
                    ADD WS-IN-AMT TO WS-TOTAL
                    ADD IN-AMT TO WS-FD-TOTAL
              END-READ
           END-PERFORM
           CLOSE IN-FILE
           GOBACK.
       LOOKUP-PARA.
           OPEN INPUT KS-FILE
           MOVE 'K001' TO KS-KEY
           READ KS-FILE
              INVALID KEY ADD 1 TO WS-NOTFOUND
              NOT INVALID KEY ADD 1 TO WS-FOUND
                 MOVE KS-DESC TO WS-LAST-DESC
           END-READ
           CLOSE KS-FILE.
       WRITE-PARA.
           OPEN OUTPUT OUT-FILE
           MOVE 'HELLO' TO OUT-REC
           WRITE OUT-REC
           IF WS-OUT-STAT = '00'
              ADD 1 TO WS-FOUND
           ELSE
              ADD 1 TO WS-DUPS
           END-IF
           CLOSE OUT-FILE.
