      *-----------------------------------------------------------------
      * CEEDAYS for lu mock: Language Environment's "convert a date to
      * a Lilian day number", as a COBOL program GnuCOBOL can link.
      *
      *   CALL "CEEDAYS" USING date picture lilian feedback
      *
      * date and picture are VSTRINGs (a halfword length, then the
      * text). The picture takes YYYY or YY, MM, DD, or YYYY/YY with DDD
      * (a day of the year); any other character stands for one
      * separator character of the date. Blanks or LOW-VALUES that end
      * the date or the picture are not read. YY is read in Language
      * Environment's default window: the 100 years starting 80 years
      * before this year.
      *
      * lilian is the day number (1582-10-15 is day 1), 0 on a failure.
      * feedback is the 12-byte condition token, all LOW-VALUES on
      * success, else severity 3 and the CEE message number, with the
      * facility id "CEE" in EBCDIC, as z/OS returns it:
      *   2507 too little data   2508 not a valid date
      *   2513 before 1582-10-15 2517 month not 1 to 12
      *   2518 picture not valid 2520 a digit is expected
      * Month names, eras and a time part in the picture are refused
      * with 2518.
      *-----------------------------------------------------------------
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CEEDAYS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-DATE-LEN          PIC S9(4) COMP-5.
       01  WS-PIC-LEN           PIC S9(4) COMP-5.
       01  WS-I                 PIC S9(4) COMP-5.
       01  WS-RUN               PIC S9(4) COMP-5.
       01  WS-CH                PIC X.
       01  WS-MSG               PIC 9(4).
       01  WS-MSG-BIN           PIC S9(4) COMP-5.
       01  WS-YEAR              PIC 9(4).
       01  WS-YEAR-DIGITS       PIC 9.
       01  WS-MONTH             PIC 99.
       01  WS-DAY               PIC 99.
       01  WS-YDAY              PIC 999.
       01  WS-HAVE-YEAR         PIC X.
       01  WS-HAVE-MONTH        PIC X.
       01  WS-HAVE-DAY          PIC X.
       01  WS-HAVE-YDAY         PIC X.
       01  WS-NUMBER            PIC 9(4).
       01  WS-FIELD             PIC X(4).
       01  WS-THIS-YEAR         PIC 9(4).
       01  WS-WINDOW            PIC 9(4).
       01  WS-LAST-DAY          PIC 99.
       01  WS-YEAR-DAYS         PIC 999.
       01  WS-LEAP              PIC X.
       01  WS-SHIFT             PIC 9(4).
       01  WS-YMD               PIC 9(8).
       01  WS-YD                PIC 9(7).
       01  WS-INT               PIC S9(9) COMP-5.
       01  WS-TOKEN.
           05  WS-TOKEN-SEV     PIC S9(4) BINARY.
           05  WS-TOKEN-MSG     PIC S9(4) BINARY.
       LINKAGE SECTION.
       01  LS-DATE.
           05  LS-DATE-LEN      PIC S9(4) BINARY.
           05  LS-DATE-TEXT     PIC X(256).
       01  LS-PICTURE.
           05  LS-PIC-LEN       PIC S9(4) BINARY.
           05  LS-PIC-TEXT      PIC X(256).
       01  LS-LILIAN            PIC S9(9) BINARY.
       01  LS-FEEDBACK          PIC X(12).
       PROCEDURE DIVISION USING LS-DATE LS-PICTURE LS-LILIAN
                                LS-FEEDBACK.
       CEE-MAIN.
           MOVE 0 TO LS-LILIAN
           MOVE 0 TO WS-MSG
           PERFORM CEE-LENGTHS
           IF WS-MSG = 0
               PERFORM CEE-READ-FIELDS
           END-IF
           IF WS-MSG = 0
               PERFORM CEE-CHECK-DATE
           END-IF
           IF WS-MSG = 0
               PERFORM CEE-LILIAN
               MOVE LOW-VALUES TO LS-FEEDBACK
           ELSE
               PERFORM CEE-FEEDBACK
           END-IF
           GOBACK.

      * The lengths of the date and the picture, less what ends them
      * in blanks or LOW-VALUES.
       CEE-LENGTHS.
           MOVE LS-DATE-LEN TO WS-DATE-LEN
           IF WS-DATE-LEN > 256
               MOVE 256 TO WS-DATE-LEN
           END-IF
           PERFORM UNTIL WS-DATE-LEN < 1
               OR (LS-DATE-TEXT(WS-DATE-LEN:1) NOT = SPACE
                   AND LS-DATE-TEXT(WS-DATE-LEN:1) NOT = LOW-VALUE)
               SUBTRACT 1 FROM WS-DATE-LEN
           END-PERFORM
           MOVE LS-PIC-LEN TO WS-PIC-LEN
           IF WS-PIC-LEN > 256
               MOVE 256 TO WS-PIC-LEN
           END-IF
           PERFORM UNTIL WS-PIC-LEN < 1
               OR (LS-PIC-TEXT(WS-PIC-LEN:1) NOT = SPACE
                   AND LS-PIC-TEXT(WS-PIC-LEN:1) NOT = LOW-VALUE)
               SUBTRACT 1 FROM WS-PIC-LEN
           END-PERFORM
           EVALUATE TRUE
               WHEN WS-PIC-LEN < 1
                   MOVE 2518 TO WS-MSG
               WHEN WS-DATE-LEN < WS-PIC-LEN
                   MOVE 2507 TO WS-MSG
           END-EVALUATE.

      * Each run of Y, M or D in the picture reads the digits at the
      * same place in the date.
       CEE-READ-FIELDS.
           MOVE 'N' TO WS-HAVE-YEAR WS-HAVE-MONTH WS-HAVE-DAY
                       WS-HAVE-YDAY
           MOVE 1 TO WS-I
           PERFORM UNTIL WS-I > WS-PIC-LEN OR WS-MSG NOT = 0
               MOVE FUNCTION UPPER-CASE(LS-PIC-TEXT(WS-I:1)) TO WS-CH
               IF WS-CH = 'Y' OR WS-CH = 'M' OR WS-CH = 'D'
                   PERFORM CEE-RUN-LENGTH
                   PERFORM CEE-CHECK-RUN
                   IF WS-MSG = 0
                       PERFORM CEE-READ-NUMBER
                   END-IF
                   IF WS-MSG = 0
                       PERFORM CEE-KEEP-FIELD
                   END-IF
                   ADD WS-RUN TO WS-I
               ELSE
                   IF WS-CH IS ALPHABETIC AND WS-CH NOT = SPACE
                       MOVE 2518 TO WS-MSG
                   END-IF
                   ADD 1 TO WS-I
               END-IF
           END-PERFORM
           IF WS-MSG = 0
               IF WS-HAVE-YEAR = 'N'
                   OR (WS-HAVE-YDAY = 'N'
                       AND (WS-HAVE-MONTH = 'N' OR WS-HAVE-DAY = 'N'))
                   OR (WS-HAVE-YDAY = 'Y'
                       AND (WS-HAVE-MONTH = 'Y' OR WS-HAVE-DAY = 'Y'))
                   MOVE 2518 TO WS-MSG
               END-IF
           END-IF.

       CEE-RUN-LENGTH.
           MOVE 1 TO WS-RUN
           PERFORM UNTIL WS-I + WS-RUN > WS-PIC-LEN
               OR FUNCTION UPPER-CASE(LS-PIC-TEXT(WS-I + WS-RUN:1))
                  NOT = WS-CH
               ADD 1 TO WS-RUN
           END-PERFORM.

      * Only YYYY, YY, MM, DD and DDD are read: any other run (MMM, a
      * month name) is a picture CEEDAYS does not take, before its
      * place in the date is looked at.
       CEE-CHECK-RUN.
           EVALUATE WS-CH ALSO WS-RUN
               WHEN 'Y' ALSO 4
               WHEN 'Y' ALSO 2
               WHEN 'M' ALSO 2
               WHEN 'D' ALSO 2
               WHEN 'D' ALSO 3
                   CONTINUE
               WHEN OTHER
                   MOVE 2518 TO WS-MSG
           END-EVALUATE.

       CEE-READ-NUMBER.
           IF WS-RUN > 4
               MOVE 2518 TO WS-MSG
           ELSE
               MOVE ZEROS TO WS-FIELD
               MOVE LS-DATE-TEXT(WS-I:WS-RUN)
                 TO WS-FIELD(5 - WS-RUN:WS-RUN)
               IF WS-FIELD IS NUMERIC
                   MOVE WS-FIELD TO WS-NUMBER
               ELSE
                   MOVE 2520 TO WS-MSG
               END-IF
           END-IF.

       CEE-KEEP-FIELD.
           EVALUATE WS-CH ALSO WS-RUN
               WHEN 'Y' ALSO 4
               WHEN 'Y' ALSO 2
                   MOVE WS-NUMBER TO WS-YEAR
                   MOVE WS-RUN TO WS-YEAR-DIGITS
                   MOVE 'Y' TO WS-HAVE-YEAR
               WHEN 'M' ALSO 2
                   MOVE WS-NUMBER TO WS-MONTH
                   MOVE 'Y' TO WS-HAVE-MONTH
               WHEN 'D' ALSO 2
                   MOVE WS-NUMBER TO WS-DAY
                   MOVE 'Y' TO WS-HAVE-DAY
               WHEN 'D' ALSO 3
                   MOVE WS-NUMBER TO WS-YDAY
                   MOVE 'Y' TO WS-HAVE-YDAY
               WHEN OTHER
                   MOVE 2518 TO WS-MSG
           END-EVALUATE.

       CEE-CHECK-DATE.
           IF WS-YEAR-DIGITS = 2
               MOVE FUNCTION CURRENT-DATE(1:4) TO WS-THIS-YEAR
               COMPUTE WS-WINDOW = WS-THIS-YEAR - 80
               COMPUTE WS-YEAR = WS-WINDOW + WS-YEAR
                                 - FUNCTION MOD(WS-WINDOW, 100)
               IF WS-YEAR < WS-WINDOW
                   ADD 100 TO WS-YEAR
               END-IF
           END-IF
           MOVE 'N' TO WS-LEAP
           IF FUNCTION MOD(WS-YEAR, 4) = 0
               AND (FUNCTION MOD(WS-YEAR, 100) NOT = 0
                    OR FUNCTION MOD(WS-YEAR, 400) = 0)
               MOVE 'Y' TO WS-LEAP
           END-IF
           IF WS-HAVE-YDAY = 'Y'
               MOVE 365 TO WS-YEAR-DAYS
               IF WS-LEAP = 'Y'
                   MOVE 366 TO WS-YEAR-DAYS
               END-IF
               EVALUATE TRUE
                   WHEN WS-YDAY < 1 OR WS-YDAY > WS-YEAR-DAYS
                       MOVE 2508 TO WS-MSG
                   WHEN WS-YEAR < 1582
                       OR (WS-YEAR = 1582 AND WS-YDAY < 288)
                       MOVE 2513 TO WS-MSG
               END-EVALUATE
           ELSE
               EVALUATE WS-MONTH
                   WHEN 2
                       MOVE 28 TO WS-LAST-DAY
                       IF WS-LEAP = 'Y'
                           MOVE 29 TO WS-LAST-DAY
                       END-IF
                   WHEN 4 WHEN 6 WHEN 9 WHEN 11
                       MOVE 30 TO WS-LAST-DAY
                   WHEN OTHER
                       MOVE 31 TO WS-LAST-DAY
               END-EVALUATE
               EVALUATE TRUE
                   WHEN WS-MONTH < 1 OR WS-MONTH > 12
                       MOVE 2517 TO WS-MSG
                   WHEN WS-DAY < 1 OR WS-DAY > WS-LAST-DAY
                       MOVE 2508 TO WS-MSG
                   WHEN WS-YEAR < 1582
                       OR (WS-YEAR = 1582 AND WS-MONTH < 10)
                       OR (WS-YEAR = 1582 AND WS-MONTH = 10
                           AND WS-DAY < 15)
                       MOVE 2513 TO WS-MSG
               END-EVALUATE
           END-IF.

      * INTEGER-OF-DATE counts 1601-01-01 as day 1, Lilian day 6654
      * (6653 on); a year before 1601 is read 400 years (146097 days) on.
       CEE-LILIAN.
           MOVE 0 TO WS-SHIFT
           IF WS-YEAR < 1601
               MOVE 400 TO WS-SHIFT
           END-IF
           IF WS-HAVE-YDAY = 'Y'
               COMPUTE WS-YD = (WS-YEAR + WS-SHIFT) * 1000 + WS-YDAY
               COMPUTE WS-INT = FUNCTION INTEGER-OF-DAY(WS-YD)
           ELSE
               COMPUTE WS-YMD = (WS-YEAR + WS-SHIFT) * 10000
                                + WS-MONTH * 100 + WS-DAY
               COMPUTE WS-INT = FUNCTION INTEGER-OF-DATE(WS-YMD)
           END-IF
           IF WS-SHIFT > 0
               SUBTRACT 146097 FROM WS-INT
           END-IF
           COMPUTE LS-LILIAN = WS-INT + 6653.

      * Severity 3, the message number, case 1 / severity 3 / control 1
      * (X'59'), then "CEE" in EBCDIC, then I_S_INFO 0.
       CEE-FEEDBACK.
           MOVE 3 TO WS-TOKEN-SEV
           MOVE WS-MSG TO WS-MSG-BIN
           MOVE WS-MSG-BIN TO WS-TOKEN-MSG
           MOVE LOW-VALUES TO LS-FEEDBACK
           MOVE WS-TOKEN TO LS-FEEDBACK(1:4)
           MOVE X'59C3C5C5' TO LS-FEEDBACK(5:4).
