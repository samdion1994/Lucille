       IDENTIFICATION DIVISION.
       PROGRAM-ID. S1.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  DCLCUST.
           10 CUST-ID         PIC X(4).
           10 CUST-NAME       PIC X(10).
           10 CUST-BAL        PIC S9(7)V99 COMP-3.
           10 CUST-QTY        PIC S9(9) COMP.
       01  WS-CNT             PIC S9(9) COMP.
       01  WS-MAXQ            PIC S9(9) COMP.
       01  WS-MINQ            PIC S9(9) COMP.
       01  WS-AVG             PIC S9(9) COMP.
       01  WS-SUM             PIC S9(7)V99 COMP-3.
       01  WS-ID              PIC X(4).
       01  WS-NAME            PIC X(10).
       01  WS-IND             PIC S9(4) COMP.
       PROCEDURE DIVISION.
       NUM-CMP.
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE QTY > 6 END-EXEC.
       MAXQ.
           EXEC SQL SELECT MAX(QTY), MIN(QTY) INTO :WS-MAXQ, :WS-MINQ
               FROM CUST END-EXEC.
       AVGQ.
           EXEC SQL SELECT AVG(QTY) INTO :WS-AVG FROM CUST END-EXEC.
       MAXID.
           EXEC SQL SELECT MAX(ID) INTO :WS-ID FROM CUST END-EXEC.
       INS-STRUCT.
           MOVE 'Z009' TO CUST-ID
           MOVE 'ZED' TO CUST-NAME
           MOVE 9.99 TO CUST-BAL
           MOVE 1 TO CUST-QTY
           EXEC SQL INSERT INTO CUST VALUES (:DCLCUST) END-EXEC
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST END-EXEC.
       INS-NULL.
           MOVE 'Z010' TO WS-ID
           MOVE 'X' TO WS-NAME
           MOVE -1 TO WS-IND
           EXEC SQL INSERT INTO CUST (ID, NAME) VALUES
               (:WS-ID, :WS-NAME :WS-IND) END-EXEC
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE NAME IS NULL END-EXEC.
       TRAIL.
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE ID = '0001  ' END-EXEC.
       VTRAIL.
           MOVE 'BOB' TO WS-NAME
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE NAME = :WS-NAME END-EXEC.
       SUMB.
           EXEC SQL SELECT SUM(BAL) INTO :WS-SUM FROM CUST
               WHERE QTY > 100 END-EXEC.
       SUMBI.
           EXEC SQL SELECT SUM(BAL) INTO :WS-SUM :WS-IND FROM CUST
               WHERE QTY > 100 END-EXEC.
       BETW.
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE ID BETWEEN 'A000' AND '9999' END-EXEC.
       UPPERQ.
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE UPPER(NAME) > 'BZZ' END-EXEC.
