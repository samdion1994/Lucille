       01 V-REC.
          05 V-ID      PIC X(3).
          05 V-CNT     PIC 9(2).
          05 V-ITEM    PIC X(2) OCCURS 1 TO 5 TIMES DEPENDING ON V-CNT.
