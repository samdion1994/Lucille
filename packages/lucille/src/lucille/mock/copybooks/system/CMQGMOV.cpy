      * CMQGMOV: generated from lucille cobol's stand-in by
      * lucille.mock.project.system_copybooks; do not edit. The same
      * fields, with each EBCDIC character code moved to the ASCII byte
      * of the same character, for GnuCOBOL's ASCII runtime.
           10  MQGMO.
               15  MQGMO-STRUCID           PIC X(4)  VALUE 'GMO '.
               15  MQGMO-VERSION           PIC S9(9) BINARY VALUE 1.
               15  MQGMO-OPTIONS           PIC S9(9) BINARY VALUE 0.
               15  MQGMO-WAITINTERVAL      PIC S9(9) BINARY VALUE 0.
               15  MQGMO-SIGNAL1           PIC S9(9) BINARY VALUE 0.
               15  MQGMO-SIGNAL2           PIC S9(9) BINARY VALUE 0.
               15  MQGMO-RESOLVEDQNAME     PIC X(48) VALUE SPACES.
