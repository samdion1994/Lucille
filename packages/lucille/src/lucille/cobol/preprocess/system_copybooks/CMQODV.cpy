      * CMQODV: stand-in for the IBM MQ Object Descriptor (MQOD)
      * copybook with initial values, shipped with lucille so a program
      * that COPYs it can be parsed, linted, and unit-tested without
      * IBM MQ SCSQCOBC. A copy of the real member on --copybook-path
      * wins.
           10  MQOD.
               15  MQOD-STRUCID            PIC X(4)  VALUE 'OD  '.
               15  MQOD-VERSION            PIC S9(9) BINARY VALUE 1.
               15  MQOD-OBJECTTYPE         PIC S9(9) BINARY VALUE 1.
               15  MQOD-OBJECTNAME         PIC X(48) VALUE SPACES.
               15  MQOD-OBJECTQMGRNAME     PIC X(48) VALUE SPACES.
               15  MQOD-DYNAMICQNAME       PIC X(48) VALUE 'CSQ.*'.
               15  MQOD-ALTERNATEUSERID    PIC X(12) VALUE SPACES.
