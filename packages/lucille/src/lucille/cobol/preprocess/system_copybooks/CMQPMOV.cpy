      * CMQPMOV: stand-in for the IBM MQ Put-Message Options (MQPMO)
      * copybook with initial values, shipped with lucille so a program
      * that COPYs it can be parsed, linted, and unit-tested without
      * IBM MQ SCSQCOBC. A copy of the real member on --copybook-path
      * wins.
           10  MQPMO-STRUCID               PIC X(4)  VALUE 'PMO '.
           10  MQPMO-VERSION               PIC S9(9) BINARY VALUE 1.
           10  MQPMO-OPTIONS               PIC S9(9) BINARY VALUE 0.
           10  MQPMO-TIMEOUT               PIC S9(9) BINARY VALUE -1.
           10  MQPMO-CONTEXT               PIC S9(9) BINARY VALUE 0.
           10  MQPMO-KNOWNDESTCOUNT        PIC S9(9) BINARY VALUE 0.
           10  MQPMO-UNKNOWNDESTCOUNT      PIC S9(9) BINARY VALUE 0.
           10  MQPMO-INVALIDDESTCOUNT      PIC S9(9) BINARY VALUE 0.
           10  MQPMO-RESOLVEDQNAME         PIC X(48) VALUE SPACES.
           10  MQPMO-RESOLVEDQMGRNAME      PIC X(48) VALUE SPACES.
