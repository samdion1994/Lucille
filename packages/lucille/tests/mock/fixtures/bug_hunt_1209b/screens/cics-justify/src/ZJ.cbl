       IDENTIFICATION DIVISION.
       PROGRAM-ID. ZJ.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-OUT                  PIC X(40).
       01  WS-CA                   PIC X(4) VALUE 'ZJST'.
       COPY JSET.
       LINKAGE SECTION.
       01  DFHCOMMAREA             PIC X(4).
       PROCEDURE DIVISION.
           MOVE SPACES TO WS-OUT
           IF EIBCALEN = 0
               MOVE 'START' TO WS-OUT
           ELSE
               EXEC CICS RECEIVE MAP('JMAP') MAPSET('JSET')
                   INTO(JMAPI) END-EXEC
               IF AMTI IS NUMERIC
                   STRING 'NUMERIC [' AMTI ']' DELIMITED BY SIZE
                       INTO WS-OUT
               ELSE
                   STRING 'NOT NUMERIC [' AMTI ']' DELIMITED BY SIZE
                       INTO WS-OUT
               END-IF
           END-IF
           MOVE LOW-VALUES TO JMAPO
           MOVE WS-OUT TO MSGO
           EXEC CICS SEND MAP('JMAP') MAPSET('JSET') FROM(JMAPO) ERASE
           END-EXEC
           EXEC CICS RETURN TRANSID('ZJST') COMMAREA(WS-CA) END-EXEC
           GOBACK.
