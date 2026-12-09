       IDENTIFICATION DIVISION.
       PROGRAM-ID. ZB.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP                 PIC S9(8) COMP VALUE 0.
       01  WS-RESP2                PIC S9(8) COMP VALUE 0.
       01  WS-RESP-D               PIC 9(4).
       01  WS-RESP2-D              PIC 9(4).
       01  WS-KEY                  PIC X(8).
       01  WS-LEN                  PIC S9(8) COMP VALUE 10.
       01  WS-TEN                  PIC X(10) VALUE 'HELLOWORLD'.
       01  WS-GOT                  PIC X(10) VALUE SPACES.
       01  WS-ITEM                 PIC X(10) VALUE 'QUEUEITEM1'.
       01  WS-USER-RECORD.
           05  USR-ID              PIC X(8).
           05  USR-PASSWORD        PIC X(8).
           05  USR-NAME            PIC X(20).
       01  WS-COMMAREA             PIC X(4) VALUE 'ZBST'.
       01  WS-CMD                  PIC X(8).
       01  WS-OUT                  PIC X(40).
       01  WS-PTR                  USAGE POINTER VALUE NULL.
       01  WS-INFO                 PIC X(20) VALUE SPACES.
       COPY BANKSET.
       COPY DFHAID.
       LINKAGE SECTION.
       01  DFHCOMMAREA             PIC X(4).
       01  LK-REC.
           05  LK-ID               PIC X(8).
           05  LK-PW               PIC X(8).
           05  LK-NAME             PIC X(20).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE SPACES TO WS-OUT
           IF EIBCALEN = 0
               MOVE 'START' TO WS-OUT
               MOVE LOW-VALUES TO SIGNMAPO
               MOVE WS-OUT TO MSGO
               EXEC CICS SEND MAP('SIGNMAP') MAPSET('BANKSET')
                   FROM(SIGNMAPO) ERASE END-EXEC
               PERFORM RET
           END-IF
           EXEC CICS RECEIVE MAP('SIGNMAP') MAPSET('BANKSET')
               INTO(SIGNMAPI) RESP(WS-RESP) END-EXEC
           IF WS-RESP NOT = DFHRESP(NORMAL)
               MOVE 'RECV FAILED' TO WS-INFO
           ELSE
               MOVE PASSWDI TO WS-CMD
               PERFORM DO-CMD
           END-IF
           MOVE WS-RESP TO WS-RESP-D
           MOVE WS-RESP2 TO WS-RESP2-D
           STRING 'R=' WS-RESP-D ' R2=' WS-RESP2-D ' U=' USERIDI
               ' ' WS-INFO DELIMITED BY SIZE INTO WS-OUT
           MOVE LOW-VALUES TO SIGNMAPO
           MOVE WS-OUT TO MSGO
           EXEC CICS SEND MAP('SIGNMAP') MAPSET('BANKSET')
               FROM(SIGNMAPO) DATAONLY END-EXEC
           PERFORM RET.

       RET.
           EXEC CICS RETURN TRANSID('ZBST') COMMAREA(WS-COMMAREA)
           END-EXEC
           GOBACK.

       DO-CMD.
           MOVE 0 TO WS-RESP WS-RESP2
           EVALUATE WS-CMD
             WHEN 'ECHO'
               CONTINUE
             WHEN 'PUTC'
               EXEC CICS PUT CONTAINER('C1') CHANNEL('CH')
                   FROM(WS-TEN) FLENGTH(10) RESP(WS-RESP) END-EXEC
             WHEN 'GETC'
               EXEC CICS GET CONTAINER('C1') CHANNEL('CH')
                   INTO(WS-GOT) FLENGTH(WS-LEN) RESP(WS-RESP)
                   RESP2(WS-RESP2) END-EXEC
               MOVE WS-GOT TO WS-INFO
             WHEN 'PUTX'
               EXEC CICS PUT CONTAINER('C2') CHANNEL('CH2')
                   FROM(WS-TEN) FLENGTH(10) RESP(WS-RESP) END-EXEC
               EXEC CICS XCTL PROGRAM('ZB2') CHANNEL('CH2') END-EXEC
             WHEN 'GETD'
               EXEC CICS GET CONTAINER('C2')
                   INTO(WS-GOT) FLENGTH(WS-LEN) RESP(WS-RESP)
                   RESP2(WS-RESP2) END-EXEC
               MOVE WS-GOT TO WS-INFO
             WHEN 'TSW'
               EXEC CICS WRITEQ TS QUEUE('abcq') FROM(WS-ITEM)
                   LENGTH(10) RESP(WS-RESP) END-EXEC
             WHEN 'TSR'
               MOVE SPACES TO WS-GOT
               MOVE 10 TO WS-LEN
               EXEC CICS READQ TS QUEUE('ABCQ') INTO(WS-GOT)
                   LENGTH(WS-LEN) ITEM(1) RESP(WS-RESP)
                   RESP2(WS-RESP2) END-EXEC
               MOVE WS-GOT TO WS-INFO
             WHEN 'RNX'
               MOVE 'ALICE' TO WS-KEY
               EXEC CICS READNEXT FILE('USERS') INTO(WS-USER-RECORD)
                   RIDFLD(WS-KEY) RESP(WS-RESP) RESP2(WS-RESP2)
               END-EXEC
             WHEN 'SETR'
               MOVE 'BOB' TO WS-KEY
               EXEC CICS READ FILE('USERS') SET(WS-PTR)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
               SET ADDRESS OF LK-REC TO WS-PTR
               IF WS-PTR = NULL
                   MOVE 'NULL POINTER' TO WS-INFO
               ELSE
                   MOVE LK-NAME TO WS-INFO
               END-IF
             WHEN 'NOERASE'
               MOVE LOW-VALUES TO MENUMAPO
               MOVE 'NO ERASE' TO UNAMEO
               EXEC CICS SEND MAP('MENUMAP') MAPSET('BANKSET')
                   FROM(MENUMAPO) END-EXEC
               PERFORM RET
             WHEN OTHER
               MOVE 'UNKNOWN' TO WS-INFO
           END-EVALUATE.
