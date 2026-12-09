       IDENTIFICATION DIVISION.
       PROGRAM-ID. SQ2.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  WS-ID              PIC X(4).
       01  WS-PREV            PIC X(4) VALUE LOW-VALUES.
       01  WS-ORDER           PIC X(12) VALUE SPACES.
       01  WS-PTR             PIC 9(3) VALUE 1.
       01  WS-SEQERR          PIC 9(3) VALUE 0.
       01  WS-CNT             PIC S9(9) COMP VALUE 0.
           EXEC SQL DECLARE C1 CURSOR FOR
               SELECT ID FROM CUST ORDER BY ID
           END-EXEC.
       PROCEDURE DIVISION.
       MAIN-PARA.
           EXEC SQL OPEN C1 END-EXEC
           PERFORM UNTIL SQLCODE NOT = 0
              EXEC SQL FETCH C1 INTO :WS-ID END-EXEC
              IF SQLCODE = 0
                 IF WS-ID < WS-PREV
                    ADD 1 TO WS-SEQERR
                 END-IF
                 MOVE WS-ID TO WS-PREV
                 STRING WS-ID DELIMITED BY SIZE INTO WS-ORDER
                    WITH POINTER WS-PTR
              END-IF
           END-PERFORM
           EXEC SQL CLOSE C1 END-EXEC.
       RANGE-PARA.
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE ID > '9999' END-EXEC.
