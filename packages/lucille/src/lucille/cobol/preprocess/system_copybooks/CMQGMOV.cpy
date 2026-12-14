      * CMQGMOV: stand-in for the IBM MQ Get-Message Options (MQGMO)
      * copybook with initial values, shipped with lucille so a program
      * that COPYs it can be parsed, linted, and unit-tested without
      * IBM MQ SCSQCOBC. A copy of the real member on --copybook-path
      * wins.
           10  MQGMO.
               15  MQGMO-STRUCID           PIC X(4)  VALUE 'GMO '.
               15  MQGMO-VERSION           PIC S9(9) BINARY VALUE 1.
               15  MQGMO-OPTIONS           PIC S9(9) BINARY VALUE 0.
               15  MQGMO-WAITINTERVAL      PIC S9(9) BINARY VALUE 0.
               15  MQGMO-SIGNAL1           PIC S9(9) BINARY VALUE 0.
               15  MQGMO-SIGNAL2           PIC S9(9) BINARY VALUE 0.
               15  MQGMO-RESOLVEDQNAME     PIC X(48) VALUE SPACES.
