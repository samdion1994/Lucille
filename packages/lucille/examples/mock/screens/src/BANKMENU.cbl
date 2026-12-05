       IDENTIFICATION DIVISION.
       PROGRAM-ID. BANKMENU.
      * Transaction MENU: greets the user BANKSGN signed on. PF3 signs
      * off, back to BANKSGN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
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
               EXEC CICS XCTL
                   PROGRAM('BANKSGN')
               END-EXEC
           END-IF
           MOVE DFHCOMMAREA TO WS-COMMAREA
           IF EIBAID = DFHPF3
               EXEC CICS XCTL
                   PROGRAM('BANKSGN')
               END-EXEC
           END-IF
           MOVE LOW-VALUES TO MENUMAPO
           MOVE CA-USER-NAME TO UNAMEO
           EXEC CICS SEND
               MAP('MENUMAP')
               MAPSET('BANKSET')
               FROM(MENUMAPO)
               ERASE
           END-EXEC
           EXEC CICS RETURN
               TRANSID('MENU')
               COMMAREA(WS-COMMAREA)
           END-EXEC.
