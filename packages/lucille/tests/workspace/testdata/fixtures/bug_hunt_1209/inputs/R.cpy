       01 REC.
          05 TYP  PIC X.
          05 BODY PIC X(6).
          05 BODY-A REDEFINES BODY.
             10 AMT PIC S9(5)V99 COMP-3.
             10 FILLER PIC X(2).
          05 BODY-B REDEFINES BODY.
             10 NAME PIC X(4).
             10 CNT  PIC 9(2).
          05 TAIL PIC X(2).
