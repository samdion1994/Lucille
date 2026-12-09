       01 CUST-REC.
          05 CUST-KEY     PIC S9(7) COMP-3.
          05 CUST-STATUS  PIC X.
             88 CUST-ACTIVE   VALUE 'A'.
             88 CUST-CLOSED   VALUE 'C'.
          05 CUST-TYPE    PIC 9.
             88 CUST-TYPE-OK  VALUE 1 THRU 3.
          05 CUST-AMT     PIC S9(5)V99 COMP-3 OCCURS 3.
          05 CUST-BAL     PIC S9(7)V99.
          05 CUST-DATE    PIC 9(8).
          05 CUST-DATE-R REDEFINES CUST-DATE.
             10 CUST-YYYY PIC 9(4).
             10 CUST-MM   PIC 99.
                88 VALID-MM VALUE 1 THRU 12.
             10 CUST-DD   PIC 99.
          05 CUST-CNT     PIC S9(4) COMP.
          05 CUST-RATE    COMP-2.
          05 FILLER       PIC X(2).
