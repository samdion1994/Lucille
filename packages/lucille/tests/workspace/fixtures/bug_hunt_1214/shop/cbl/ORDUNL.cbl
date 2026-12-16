       IDENTIFICATION DIVISION.
       PROGRAM-ID. ORDUNL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 FUNC-GN                PIC X(4) VALUE 'GN  '.
       01 FUNC-GNP               PIC X(4) VALUE 'GNP '.
       01 ROOT-SSA.
          05 FILLER              PIC X(9) VALUE 'ORDHDR   '.
       01 CHILD-SSA.
          05 FILLER              PIC X(9) VALUE 'ORDLINE  '.
       01 IO-AREA                PIC X(200).
       LINKAGE SECTION.
       01 ORD-PCB.
          05 PCB-DBD             PIC X(8).
          05 PCB-STATUS          PIC XX.
       PROCEDURE DIVISION USING ORD-PCB.
           CALL 'CBLTDLI' USING FUNC-GN ORD-PCB IO-AREA ROOT-SSA.
           CALL 'CBLTDLI' USING FUNC-GNP ORD-PCB IO-AREA CHILD-SSA.
           GOBACK.
