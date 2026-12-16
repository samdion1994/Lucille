       IDENTIFICATION DIVISION.
       PROGRAM-ID. IFPPGM.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  FUNC-GU    PIC X(4) VALUE 'GU  '.
       01  FUNC-GN    PIC X(4) VALUE 'GN  '.
       01  FUNC-ISRT  PIC X(4) VALUE 'ISRT'.
       01  FUNC-CHNG  PIC X(4) VALUE 'CHNG'.
       01  MSG        PIC X(80).
       01  SEG-IO     PIC X(80).
       01  AIB.
           05 AIBID   PIC X(8) VALUE 'DFSAIB  '.
           05 AIBRSNM1 PIC X(8) VALUE 'IOPCB   '.
       01  SSA1       PIC X(9) VALUE 'CUSTSEG '.
       LINKAGE SECTION.
       01  IO-PCB.
           05 FILLER  PIC X(10).
       01  ALT-PCB.
           05 FILLER  PIC X(10).
       01  DB-PCB.
           05 FILLER  PIC X(10).
       PROCEDURE DIVISION USING IO-PCB DB-PCB.
           CALL 'CBLTDLI' USING FUNC-GU IO-PCB MSG.
           CALL 'CBLTDLI' USING FUNC-ISRT IO-PCB MSG.
           GOBACK.
