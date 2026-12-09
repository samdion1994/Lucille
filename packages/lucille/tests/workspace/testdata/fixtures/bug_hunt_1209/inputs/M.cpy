       01 REC.
          05 IDNUM   PIC X(9).
          05 SSN-R REDEFINES IDNUM.
             10 CUST-SSN PIC 9(9).
          05 HOLDER OCCURS 2.
             10 CARD-NUMBER PIC X(16).
             10 FIRST-NAME  PIC X(10).
          05 CUST-EMAIL PIC X(30).
