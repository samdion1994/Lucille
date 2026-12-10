       IDENTIFICATION DIVISION.
       PROGRAM-ID. CPY1.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO INFILE FILE STATUS IS WS-IN-ST.
           SELECT OUT-FILE ASSIGN TO OUTFILE FILE STATUS IS WS-OUT-ST.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE RECORDING MODE F.
       01  IN-REC             PIC X(10).
       FD  OUT-FILE RECORDING MODE F.
       01  OUT-REC            PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-IN-ST           PIC XX.
       01  WS-OUT-ST          PIC XX.
       01  WS-EOF             PIC X VALUE 'N'.
       01  WS-N               PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           OPEN INPUT IN-FILE OUTPUT OUT-FILE
           PERFORM UNTIL WS-EOF = 'Y'
              READ IN-FILE AT END MOVE 'Y' TO WS-EOF
              NOT AT END
                 ADD 1 TO WS-N
                 MOVE IN-REC TO OUT-REC
                 WRITE OUT-REC
              END-READ
           END-PERFORM
           CLOSE IN-FILE OUT-FILE
           IF WS-N = 0 MOVE 4 TO RETURN-CODE END-IF
           GOBACK.
