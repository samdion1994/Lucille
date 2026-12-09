       01 REC.
          05 REC-TYPE PIC X.
             88 TYPE-AMT VALUE 'A'.
             88 TYPE-NAME VALUE 'N'.
          05 REC-ID   PIC 9(8).
          05 BODY     PIC X(6).
          05 BODY-A REDEFINES BODY.
             10 AMT PIC S9(9)V99 COMP-3.
          05 REC-DESC PIC X(10).
