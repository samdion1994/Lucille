      * CMQODV: stand-in for the IBM MQ Object Descriptor (MQOD)
      * copybook with initial values, shipped with lucille so a program
      * that COPYs it can be parsed, linted, and unit-tested without
      * IBM MQ SCSQCOBC. A copy of the real member on --copybook-path
      * wins.
           10  MQOD-STRUCID                PIC X(4)  VALUE 'OD  '.
           10  MQOD-VERSION                PIC S9(9) BINARY VALUE 1.
           10  MQOD-OBJECTTYPE             PIC S9(9) BINARY VALUE 1.
           10  MQOD-OBJECTNAME             PIC X(48) VALUE SPACES.
           10  MQOD-OBJECTQMGRNAME         PIC X(48) VALUE SPACES.
           10  MQOD-DYNAMICQNAME           PIC X(48) VALUE 'CSQ.*'.
           10  MQOD-ALTERNATEUSERID        PIC X(12) VALUE SPACES.
