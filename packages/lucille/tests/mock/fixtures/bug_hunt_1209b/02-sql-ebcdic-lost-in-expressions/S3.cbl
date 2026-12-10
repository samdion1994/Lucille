       IDENTIFICATION DIVISION.
       PROGRAM-ID. S3.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
           EXEC SQL INCLUDE SQLCA END-EXEC.
       01  DCLCUST.
           10 CUST-ID         PIC X(4).
           10 CUST-NAME       PIC X(10).
           10 CUST-BAL        PIC S9(7)V99 COMP-3.
           10 CUST-QTY        PIC S9(9) COMP.
       01  WS-CNT             PIC S9(9) COMP.
       01  WS-ID              PIC X(4).
       01  WS-FIRST           PIC X(4).
       01  WS-NAME            PIC X(10).
           EXEC SQL DECLARE C1 CURSOR FOR
               SELECT ID, NAME, BAL, QTY FROM CUST ORDER BY ID
           END-EXEC.
           EXEC SQL DECLARE C2 CURSOR FOR
               SELECT ID FROM CUST ORDER BY UPPER(ID)
           END-EXEC.
           EXEC SQL DECLARE C3 CURSOR FOR
               SELECT ID, QTY FROM CUST FOR UPDATE OF QTY
           END-EXEC.
       PROCEDURE DIVISION.
       SUBQ.
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE SUBSTR(ID, 1, 1) > '9' END-EXEC.
       PADDED.
           MOVE '01' TO WS-ID
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE ID = :WS-ID END-EXEC.
       FETCHS.
           EXEC SQL OPEN C1 END-EXEC
           EXEC SQL FETCH C1 INTO :DCLCUST END-EXEC
           EXEC SQL CLOSE C1 END-EXEC.
       ORDEXPR.
           EXEC SQL OPEN C2 END-EXEC
           EXEC SQL FETCH C2 INTO :WS-FIRST END-EXEC
           EXEC SQL CLOSE C2 END-EXEC.
       CASEQ.
           EXEC SQL SELECT COUNT(*) INTO :WS-CNT FROM CUST
               WHERE CASE WHEN ID < '0' THEN 1 ELSE 0 END = 1
           END-EXEC.
