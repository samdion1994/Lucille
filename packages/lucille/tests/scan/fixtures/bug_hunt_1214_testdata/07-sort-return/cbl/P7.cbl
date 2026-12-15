       IDENTIFICATION DIVISION.
       PROGRAM-ID. P7.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT INF ASSIGN TO INDD.
           SELECT OUTF ASSIGN TO OUTDD.
           SELECT SRTF ASSIGN TO SORTWK.
           SELECT CUSTF ASSIGN TO CUSTDD
              ORGANIZATION IS INDEXED ACCESS IS RANDOM
              RECORD KEY IS CUST-ID.
       DATA DIVISION.
       FILE SECTION.
       FD INF.
       01 IN-REC.
          05 IN-CUST      PIC 9(6).
          05 IN-AMT       PIC S9(7)V99 COMP-3.
       FD OUTF.
       01 OUT-REC.
          05 OUT-CUST     PIC 9(6).
          05 OUT-AMT      PIC S9(7)V99 COMP-3.
       SD SRTF.
       01 SRT-REC.
          05 SRT-CUST     PIC 9(6).
          05 SRT-AMT      PIC S9(7)V99 COMP-3.
       FD CUSTF.
       01 CUST-REC.
          05 CUST-ID      PIC 9(6).
          05 CUST-NAME    PIC X(20).
       WORKING-STORAGE SECTION.
       01 WS-EOF PIC X VALUE 'N'.
       PROCEDURE DIVISION.
           SORT SRTF ON ASCENDING KEY SRT-CUST
              USING INF
              OUTPUT PROCEDURE 200-OUT
           GOBACK.
       200-OUT.
           OPEN INPUT CUSTF
           PERFORM UNTIL WS-EOF = 'Y'
              RETURN SRTF AT END MOVE 'Y' TO WS-EOF
              NOT AT END
                 MOVE SRT-CUST TO CUST-ID
                 READ CUSTF INVALID KEY DISPLAY 'X' END-READ
              END-RETURN
           END-PERFORM.
