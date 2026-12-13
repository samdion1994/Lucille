       01  U-REC.
           05  U-ID      PIC 9(2).
           05  U-CODE    PIC X(1).
           05  U-FLAG    PIC X.
               88 U-YES  VALUE 'Y'.
               88 U-NO   VALUE 'N'.
           05  U-AMT     PIC S9(3)V99 COMP-3.
           05  U-TAB OCCURS 3 TIMES.
               10 U-T    PIC 9(2).
