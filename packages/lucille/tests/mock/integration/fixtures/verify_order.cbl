       IDENTIFICATION DIVISION.
       PROGRAM-ID. VORDER.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT IN-FILE ASSIGN TO "INFILE"
               ORGANIZATION IS SEQUENTIAL
               FILE STATUS IS WS-IN-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  IN-FILE.
       01  IN-REC                PIC X(10).
       WORKING-STORAGE SECTION.
       01  WS-IN-STATUS          PIC XX.
       01  WS-MODE               PIC X(4) VALUE "GOOD".
       01  WS-COUNT              PIC 9(4) VALUE 0.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-MODE = "GOOD"
               OPEN INPUT IN-FILE
               READ IN-FILE
               CALL "AUDIT" USING WS-COUNT
               READ IN-FILE
               CLOSE IN-FILE
               CALL "COMMIT"
           ELSE
               READ IN-FILE
               OPEN INPUT IN-FILE
               CALL "COMMIT"
               CLOSE IN-FILE
               CALL "AUDIT" USING WS-COUNT
           END-IF
           ADD 1 TO WS-COUNT.
