       01 N-REC.
          05 N-ID      PIC X(3).
          05 N-CNT     PIC 9(2).
          05 N-AMT     PIC 9(3) OCCURS 0 TO 2 TIMES DEPENDING ON N-CNT.
