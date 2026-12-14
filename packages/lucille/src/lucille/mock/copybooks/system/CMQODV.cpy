      * CMQODV: generated from lucille cobol's stand-in by
      * lucille.mock.project.system_copybooks; do not edit. The same
      * fields, with each EBCDIC character code moved to the ASCII byte
      * of the same character, for GnuCOBOL's ASCII runtime.
           10  MQOD.
               15  MQOD-STRUCID            PIC X(4)  VALUE 'OD  '.
               15  MQOD-VERSION            PIC S9(9) BINARY VALUE 1.
               15  MQOD-OBJECTTYPE         PIC S9(9) BINARY VALUE 1.
               15  MQOD-OBJECTNAME         PIC X(48) VALUE SPACES.
               15  MQOD-OBJECTQMGRNAME     PIC X(48) VALUE SPACES.
               15  MQOD-DYNAMICQNAME       PIC X(48) VALUE 'CSQ.*'.
               15  MQOD-ALTERNATEUSERID    PIC X(12) VALUE SPACES.
