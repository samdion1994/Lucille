       01 CUST.
          05 CUST-ID   PIC 9(4).
          05 IDNUM     PIC X(5).
          05 SSN-R REDEFINES IDNUM.
             10 CUST-SSN PIC 9(9) COMP-3.
          05 CUST-NAME PIC X(10).
