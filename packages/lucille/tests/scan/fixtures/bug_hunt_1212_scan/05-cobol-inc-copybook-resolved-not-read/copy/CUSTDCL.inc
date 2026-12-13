           EXEC SQL DECLARE CUSTOMER TABLE
           ( CUST_ID INTEGER NOT NULL,
             CUST_NAME CHAR(30) )
           END-EXEC.
       01  DCLCUSTOMER.
           10 CUST-ID   PIC S9(9) COMP.
           10 CUST-NAME PIC X(30).
