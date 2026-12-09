       IDENTIFICATION DIVISION.
       PROGRAM-ID. ZT.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP                 PIC S9(8) COMP.
       01  WS-RESP-D               PIC 9(4).
       01  WS-KEY                  PIC X(8).
       01  WS-LEN                  PIC S9(4) COMP VALUE 40.
       01  WS-LEN-D                PIC 9(4).
       01  WS-ABS                  PIC S9(15) COMP-3.
       01  WS-TIME                 PIC X(6).
       01  WS-CD                   PIC X(21).
       01  WS-EIBT                 PIC 9(7).
       01  WS-BIG                  PIC X(40).
       01  WS-SMALL                PIC X(4).
       01  WS-TEN                  PIC X(10) VALUE 'ABCDEFGHIJ'.
       01  WS-USER-RECORD.
           05  USR-ID              PIC X(8).
           05  USR-PASSWORD        PIC X(8).
           05  USR-NAME            PIC X(20).
       01  WS-COMMAREA             PIC X(4) VALUE 'ZTST'.
       01  WS-CMD                  PIC X(8).
       01  WS-OUT                  PIC X(40).
       COPY BANKSET.
       COPY DFHAID.
       LINKAGE SECTION.
       01  DFHCOMMAREA             PIC X(4).
       PROCEDURE DIVISION.
       MAIN-PARA.
           MOVE SPACES TO WS-OUT
           IF EIBCALEN = 0
               MOVE 'START' TO WS-OUT
           ELSE
               IF EIBAID = DFHPF5
                   EXEC CICS HANDLE AID PF5(PF5-PARA) END-EXEC
                   EXEC CICS RECEIVE MAP('SIGNMAP') MAPSET('BANKSET')
                       INTO(SIGNMAPI) END-EXEC
                   MOVE 'PF5 NOT TAKEN' TO WS-OUT
                   GO TO SEND-PARA
               END-IF
               EXEC CICS RECEIVE MAP('SIGNMAP') MAPSET('BANKSET')
                   INTO(SIGNMAPI) RESP(WS-RESP) END-EXEC
               IF WS-RESP NOT = DFHRESP(NORMAL)
                   MOVE WS-RESP TO WS-RESP-D
                   STRING 'RECV ' WS-RESP-D DELIMITED BY SIZE
                       INTO WS-OUT
               ELSE
                   MOVE USERIDI TO WS-CMD
                   PERFORM DO-CMD
               END-IF
           END-IF.
       SEND-PARA.
           MOVE LOW-VALUES TO SIGNMAPO
           MOVE WS-OUT TO MSGO
           EXEC CICS SEND MAP('SIGNMAP') MAPSET('BANKSET')
               FROM(SIGNMAPO) ERASE END-EXEC
           EXEC CICS RETURN TRANSID('ZTST') COMMAREA(WS-COMMAREA)
           END-EXEC.
           GOBACK.

       PF5-PARA.
           MOVE 'PF5 TAKEN' TO WS-OUT
           GO TO SEND-PARA.

       DO-CMD.
           EVALUATE WS-CMD
             WHEN 'CLK'
               EXEC CICS ASKTIME ABSTIME(WS-ABS) END-EXEC
               EXEC CICS FORMATTIME ABSTIME(WS-ABS) TIME(WS-TIME)
               END-EXEC
               MOVE FUNCTION CURRENT-DATE TO WS-CD
               MOVE EIBTIME TO WS-EIBT
               STRING 'T=' WS-TIME ' C=' WS-CD(9:6) ' E=' WS-EIBT
                   DELIMITED BY SIZE INTO WS-OUT
             WHEN 'GTEQ'
               MOVE 'B' TO WS-KEY
               EXEC CICS READ FILE('USERS') INTO(WS-USER-RECORD)
                   RIDFLD(WS-KEY) GTEQ RESP(WS-RESP) END-EXEC
               PERFORM SHOW
             WHEN 'BADMAP'
               EXEC CICS SEND MAP('NOMAP') MAPSET('NOSET')
                   RESP(WS-RESP) END-EXEC
               PERFORM SHOW
             WHEN 'INV'
               EXEC CICS XCTL PROGRAM('ZT2') END-EXEC
             WHEN 'WLONG'
               MOVE 'EVE     PW      Eve Long' TO WS-BIG
               MOVE 'EVE' TO WS-KEY
               EXEC CICS WRITE FILE('USERS') FROM(WS-BIG) LENGTH(40)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
               PERFORM SHOW
             WHEN 'WSHORT'
               MOVE 'FAY     PW      Fay' TO WS-BIG
               MOVE 'FAY' TO WS-KEY
               EXEC CICS WRITE FILE('USERS') FROM(WS-BIG) LENGTH(20)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
               PERFORM SHOW
             WHEN 'RWLEN'
               MOVE 'ALICE' TO WS-KEY
               EXEC CICS READ FILE('USERS') INTO(WS-USER-RECORD)
                   RIDFLD(WS-KEY) UPDATE RESP(WS-RESP) END-EXEC
               EXEC CICS REWRITE FILE('USERS') FROM(WS-USER-RECORD)
                   LENGTH(20) RESP(WS-RESP) END-EXEC
               PERFORM SHOW
             WHEN 'RNX'
               EXEC CICS READNEXT FILE('USERS') INTO(WS-USER-RECORD)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
               PERFORM SHOW
             WHEN 'SBR2'
               MOVE 'ALICE' TO WS-KEY
               EXEC CICS STARTBR FILE('USERS') RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
               EXEC CICS STARTBR FILE('USERS') RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
               PERFORM SHOW
               EXEC CICS ENDBR FILE('USERS') RESP(WS-RESP) END-EXEC
             WHEN 'PREV'
               MOVE 'BOB' TO WS-KEY
               EXEC CICS STARTBR FILE('USERS') RIDFLD(WS-KEY)
                   RESP(WS-RESP) END-EXEC
               EXEC CICS READPREV FILE('USERS') INTO(WS-USER-RECORD)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
               PERFORM SHOW
               EXEC CICS ENDBR FILE('USERS') RESP(WS-RESP) END-EXEC
             WHEN 'CONT'
               EXEC CICS PUT CONTAINER('C1') CHANNEL('CH')
                   FROM(WS-TEN) FLENGTH(10) RESP(WS-RESP) END-EXEC
               MOVE 4 TO WS-LEN
               EXEC CICS GET CONTAINER('C1') CHANNEL('CH')
                   INTO(WS-SMALL) FLENGTH(WS-LEN) RESP(WS-RESP)
               END-EXEC
               MOVE WS-RESP TO WS-RESP-D
               MOVE WS-LEN TO WS-LEN-D
               STRING 'R=' WS-RESP-D ' L=' WS-LEN-D ' ' WS-SMALL
                   DELIMITED BY SIZE INTO WS-OUT
             WHEN 'IGN'
               EXEC CICS IGNORE CONDITION NOTFND END-EXEC
               MOVE 'ZZZ' TO WS-KEY
               EXEC CICS READ FILE('USERS') INTO(WS-USER-RECORD)
                   RIDFLD(WS-KEY) END-EXEC
               MOVE 'IGNORED OK' TO WS-OUT
             WHEN 'WLONG2'
               MOVE 'EVE' TO WS-KEY
               EXEC CICS READ FILE('USERS') INTO(WS-BIG) LENGTH(WS-LEN)
                   RIDFLD(WS-KEY) RESP(WS-RESP) END-EXEC
               MOVE WS-RESP TO WS-RESP-D
               MOVE WS-LEN TO WS-LEN-D
               STRING 'R=' WS-RESP-D ' L=' WS-LEN-D ' ' WS-BIG
                   DELIMITED BY SIZE INTO WS-OUT
             WHEN 'NOH'
               MOVE 'ZZZ' TO WS-KEY
               EXEC CICS READ FILE('USERS') INTO(WS-USER-RECORD)
                   RIDFLD(WS-KEY) NOHANDLE END-EXEC
               MOVE EIBRESP TO WS-RESP
               PERFORM SHOW
             WHEN 'MENUDO'
               MOVE LOW-VALUES TO MENUMAPO
               MOVE 'DATA ONLY' TO UNAMEO
               EXEC CICS SEND MAP('MENUMAP') MAPSET('BANKSET')
                   FROM(MENUMAPO) DATAONLY END-EXEC
               EXEC CICS RETURN TRANSID('ZTST') COMMAREA(WS-COMMAREA)
               END-EXEC
             WHEN 'RETCA'
               EXEC CICS RETURN COMMAREA(WS-COMMAREA)
                   RESP(WS-RESP) END-EXEC
               PERFORM SHOW
             WHEN OTHER
               MOVE 'UNKNOWN' TO WS-OUT
           END-EVALUATE.

       SHOW.
           MOVE WS-RESP TO WS-RESP-D
           STRING 'R=' WS-RESP-D ' K=' WS-KEY ' ' USR-NAME
               DELIMITED BY SIZE INTO WS-OUT.
