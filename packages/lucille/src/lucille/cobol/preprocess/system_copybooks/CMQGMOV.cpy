      * CMQGMOV: stand-in for the IBM MQ Get-Message Options (MQGMO)
      * copybook with initial values, shipped with lucille so a program
      * that COPYs it can be parsed, linted, and unit-tested without
      * IBM MQ SCSQCOBC. A copy of the real member on --copybook-path
      * wins.
           10  MQGMO-STRUCID               PIC X(4)  VALUE 'GMO '.
           10  MQGMO-VERSION               PIC S9(9) BINARY VALUE 1.
           10  MQGMO-OPTIONS               PIC S9(9) BINARY VALUE 0.
           10  MQGMO-WAITINTERVAL          PIC S9(9) BINARY VALUE 0.
           10  MQGMO-SIGNAL1               PIC S9(9) BINARY VALUE 0.
           10  MQGMO-SIGNAL2               PIC S9(9) BINARY VALUE 0.
           10  MQGMO-RESOLVEDQNAME         PIC X(48) VALUE SPACES.
