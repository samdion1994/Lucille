       IDENTIFICATION DIVISION.
       PROGRAM-ID. BANKSGN.
      * Transaction SGON: the sign-on screen. Reads the user from file
      * USERS and hands a signed-on user to BANKMENU.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-RESP                 PIC S9(8) COMP.
       01  WS-USER-RECORD.
           05  USR-ID              PIC X(8).
           05  USR-PASSWORD        PIC X(8).
           05  USR-NAME            PIC X(20).
       01  WS-COMMAREA.
           05  CA-USER-ID          PIC X(8).
           05  CA-USER-NAME        PIC X(20).
       COPY BANKSET.
       COPY DFHAID.
       LINKAGE SECTION.
       01  DFHCOMMAREA             PIC X(28).
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF EIBCALEN = 0
               MOVE LOW-VALUES TO SIGNMAPO
               PERFORM SEND-SIGNON
           ELSE
               IF EIBAID = DFHENTER
                   PERFORM CHECK-USER
               ELSE
                   MOVE LOW-VALUES TO SIGNMAPO
                   MOVE 'Press ENTER to sign on' TO MSGO
                   PERFORM SEND-SIGNON
               END-IF
           END-IF
           EXEC CICS RETURN
               TRANSID('SGON')
               COMMAREA(WS-COMMAREA)
           END-EXEC.

       CHECK-USER.
           EXEC CICS RECEIVE
               MAP('SIGNMAP')
               MAPSET('BANKSET')
               INTO(SIGNMAPI)
               RESP(WS-RESP)
           END-EXEC
           EXEC CICS READ
               FILE('USERS')
               INTO(WS-USER-RECORD)
               RIDFLD(USERIDI)
               RESP(WS-RESP)
           END-EXEC
           EVALUATE TRUE
               WHEN WS-RESP = DFHRESP(NOTFND)
                   MOVE 'User not found' TO MSGO
                   PERFORM SEND-SIGNON
               WHEN WS-RESP NOT = DFHRESP(NORMAL)
                   MOVE 'The user file cannot be read' TO MSGO
                   PERFORM SEND-SIGNON
               WHEN USR-PASSWORD NOT = PASSWDI
                   MOVE 'Wrong password' TO MSGO
                   PERFORM SEND-SIGNON
               WHEN OTHER
                   MOVE USR-ID TO CA-USER-ID
                   MOVE USR-NAME TO CA-USER-NAME
                   EXEC CICS XCTL
                       PROGRAM('BANKMENU')
                       COMMAREA(WS-COMMAREA)
                   END-EXEC
           END-EVALUATE.

       SEND-SIGNON.
           EXEC CICS SEND
               MAP('SIGNMAP')
               MAPSET('BANKSET')
               FROM(SIGNMAPO)
               ERASE
           END-EXEC.
