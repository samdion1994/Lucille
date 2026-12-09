       IDENTIFICATION DIVISION.
       PROGRAM-ID. SRT.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-IN-ST.
           SELECT OUT-FILE ASSIGN TO OUTFILE
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-OUT-ST.
           SELECT SRT-FILE ASSIGN TO SORTWK.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC.
           05 IN-KEY   PIC X(4).
           05 IN-AMT   PIC 9(5).
       FD  OUT-FILE.
       01  OUT-REC.
           05 OUT-KEY  PIC X(4).
           05 OUT-AMT  PIC 9(5).
       SD  SRT-FILE.
       01  SRT-REC.
           05 SRT-KEY  PIC X(4).
           05 SRT-AMT  PIC 9(5).
       WORKING-STORAGE SECTION.
       01  WS-IN-ST    PIC XX.
       01  WS-OUT-ST   PIC XX.
       01  WS-EOF      PIC X VALUE 'N'.
       01  WS-COUNT    PIC 9(5) VALUE 0.
       01  WS-TOTAL    PIC 9(7) VALUE 0.
       01  WS-FIRST    PIC X(4) VALUE SPACES.
       PROCEDURE DIVISION.
       MAIN-PARA.
           SORT SRT-FILE ON ASCENDING KEY SRT-KEY
               INPUT PROCEDURE IS 1000-IN
               OUTPUT PROCEDURE IS 2000-OUT
           STOP RUN.
       1000-IN.
           OPEN INPUT IN-FILE
           PERFORM UNTIL WS-EOF = 'Y'
               READ IN-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END
                       IF IN-AMT > 0
                           MOVE IN-REC TO SRT-REC
                           RELEASE SRT-REC
                       END-IF
               END-READ
           END-PERFORM
           CLOSE IN-FILE.
       2000-OUT.
           MOVE 'N' TO WS-EOF
           OPEN OUTPUT OUT-FILE
           PERFORM UNTIL WS-EOF = 'Y'
               RETURN SRT-FILE
                   AT END MOVE 'Y' TO WS-EOF
                   NOT AT END
                       ADD 1 TO WS-COUNT
                       ADD SRT-AMT TO WS-TOTAL
                       IF WS-COUNT = 1
                           MOVE SRT-KEY TO WS-FIRST
                       END-IF
                       WRITE OUT-REC FROM SRT-REC
               END-RETURN
           END-PERFORM
           CLOSE OUT-FILE.
