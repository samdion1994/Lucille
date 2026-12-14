      * CMQPMOV: generated from lucille cobol's stand-in by
      * lucille.mock.project.system_copybooks; do not edit. The same
      * fields, with each EBCDIC character code moved to the ASCII byte
      * of the same character, for GnuCOBOL's ASCII runtime.
           10  MQPMO.
               15  MQPMO-STRUCID           PIC X(4)  VALUE 'PMO '.
               15  MQPMO-VERSION           PIC S9(9) BINARY VALUE 1.
               15  MQPMO-OPTIONS           PIC S9(9) BINARY VALUE 0.
               15  MQPMO-TIMEOUT           PIC S9(9) BINARY VALUE -1.
               15  MQPMO-CONTEXT           PIC S9(9) BINARY VALUE 0.
               15  MQPMO-KNOWNDESTCOUNT    PIC S9(9) BINARY VALUE 0.
               15  MQPMO-UNKNOWNDESTCOUNT  PIC S9(9) BINARY VALUE 0.
               15  MQPMO-INVALIDDESTCOUNT  PIC S9(9) BINARY VALUE 0.
               15  MQPMO-RESOLVEDQNAME     PIC X(48) VALUE SPACES.
               15  MQPMO-RESOLVEDQMGRNAME  PIC X(48) VALUE SPACES.
