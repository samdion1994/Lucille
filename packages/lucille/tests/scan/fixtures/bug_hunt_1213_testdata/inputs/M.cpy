       01  M-REC.
           05  M-DOB-TXT     PIC X(10).
           05  M-BIRTH-DATE  PIC 9(8).
           05  M-DOB-6       PIC X(6).
           05  M-DOB-N6      PIC 9(6).
           05  M-DOB-JUL     PIC 9(5).
           05  M-DOB-P       PIC S9(7) COMP-3.
           05  M-GENDER      PIC X.
               88 M-MALE     VALUE 'M'.
               88 M-FEMALE   VALUE 'F'.
           05  M-ZIP         PIC 9(5).
           05  M-FIRST-NAME  PIC X(12).
           05  M-ADDR-LINE-1 PIC X(20).
           05  M-STATE       PIC X(2).
           05  M-PHONE       PIC X(14).
           05  M-ACCT-ID     PIC 9(11).
           05  M-PASSWORD    PIC X(8).
           05  M-SALARY      PIC S9(7)V99 COMP-3.
           05  M-TAX-ID      PIC X(9).
           05  M-IBAN        PIC X(22).
