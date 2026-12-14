      * CMQV: stand-in for the IBM MQ constants copybook of the same
      * name, shipped with lucille so a program that COPYs it can be
      * parsed, linted, and unit-tested without IBM MQ SCSQCOBC.
      * A copy of the real member on --copybook-path wins.
           10  MQCC-OK                     PIC S9(9) BINARY VALUE 0.
           10  MQCC-WARNING                PIC S9(9) BINARY VALUE 1.
           10  MQCC-FAILED                 PIC S9(9) BINARY VALUE 2.
           10  MQCC-UNKNOWN                PIC S9(9) BINARY VALUE -1.
           10  MQRC-NONE                   PIC S9(9) BINARY VALUE 0.
           10  MQRC-BACKED-OUT             PIC S9(9) BINARY VALUE 2003.
           10  MQRC-CONNECTION-BROKEN      PIC S9(9) BINARY VALUE 2009.
           10  MQRC-GET-INHIBITED          PIC S9(9) BINARY VALUE 2016.
           10  MQRC-HCONN-ERROR            PIC S9(9) BINARY VALUE 2018.
           10  MQRC-HOBJ-ERROR             PIC S9(9) BINARY VALUE 2019.
           10  MQRC-NO-MSG-AVAILABLE       PIC S9(9) BINARY VALUE 2033.
           10  MQRC-NOT-AUTHORIZED         PIC S9(9) BINARY VALUE 2035.
           10  MQRC-OPTION-NOT-VALID-FOR-TYPE
                                           PIC S9(9) BINARY VALUE 2045.
           10  MQRC-PUT-INHIBITED          PIC S9(9) BINARY VALUE 2051.
           10  MQRC-Q-FULL                 PIC S9(9) BINARY VALUE 2053.
           10  MQRC-Q-MGR-NOT-AVAILABLE    PIC S9(9) BINARY VALUE 2059.
           10  MQRC-TRUNCATED-MSG-ACCEPTED PIC S9(9) BINARY VALUE 2079.
           10  MQRC-TRUNCATED-MSG-FAILED   PIC S9(9) BINARY VALUE 2080.
           10  MQRC-UNKNOWN-OBJECT-NAME    PIC S9(9) BINARY VALUE 2085.
           10  MQOO-BIND-AS-Q-DEF          PIC S9(9) BINARY VALUE 0.
           10  MQOO-INPUT-AS-Q-DEF         PIC S9(9) BINARY VALUE 1.
           10  MQOO-INPUT-SHARED           PIC S9(9) BINARY VALUE 2.
           10  MQOO-INPUT-EXCLUSIVE        PIC S9(9) BINARY VALUE 4.
           10  MQOO-BROWSE                 PIC S9(9) BINARY VALUE 8.
           10  MQOO-OUTPUT                 PIC S9(9) BINARY VALUE 16.
           10  MQOO-INQUIRE                PIC S9(9) BINARY VALUE 32.
           10  MQOO-SET                    PIC S9(9) BINARY VALUE 64.
           10  MQOO-SAVE-ALL-CONTEXT       PIC S9(9) BINARY VALUE 128.
           10  MQOO-PASS-IDENTITY-CONTEXT  PIC S9(9) BINARY VALUE 256.
           10  MQOO-PASS-ALL-CONTEXT       PIC S9(9) BINARY VALUE 512.
           10  MQOO-SET-IDENTITY-CONTEXT   PIC S9(9) BINARY VALUE 1024.
           10  MQOO-SET-ALL-CONTEXT        PIC S9(9) BINARY VALUE 2048.
           10  MQOO-ALTERNATE-USER-AUTHORITY
                                           PIC S9(9) BINARY VALUE 4096.
           10  MQOO-FAIL-IF-QUIESCING      PIC S9(9) BINARY VALUE 8192.
           10  MQOO-BIND-ON-OPEN           PIC S9(9) BINARY VALUE 16384.
           10  MQOO-BIND-NOT-FIXED         PIC S9(9) BINARY VALUE 32768.
           10  MQCO-NONE                   PIC S9(9) BINARY VALUE 0.
           10  MQCO-DELETE                 PIC S9(9) BINARY VALUE 1.
           10  MQCO-DELETE-PURGE           PIC S9(9) BINARY VALUE 2.
           10  MQCO-KEEP-SUB               PIC S9(9) BINARY VALUE 4.
           10  MQCO-REMOVE-SUB             PIC S9(9) BINARY VALUE 8.
           10  MQCO-QUIESCE                PIC S9(9) BINARY VALUE 32.
           10  MQGMO-NONE                  PIC S9(9) BINARY VALUE 0.
           10  MQGMO-NO-WAIT               PIC S9(9) BINARY VALUE 0.
           10  MQGMO-WAIT                  PIC S9(9) BINARY VALUE 1.
           10  MQGMO-SYNCPOINT             PIC S9(9) BINARY VALUE 2.
           10  MQGMO-NO-SYNCPOINT          PIC S9(9) BINARY VALUE 4.
           10  MQGMO-SET-SIGNAL            PIC S9(9) BINARY VALUE 8.
           10  MQGMO-BROWSE-FIRST          PIC S9(9) BINARY VALUE 16.
           10  MQGMO-BROWSE-NEXT           PIC S9(9) BINARY VALUE 32.
           10  MQGMO-ACCEPT-TRUNCATED-MSG  PIC S9(9) BINARY VALUE 64.
           10  MQGMO-MARK-SKIP-BACKOUT     PIC S9(9) BINARY VALUE 128.
           10  MQGMO-MSG-UNDER-CURSOR      PIC S9(9) BINARY VALUE 256.
           10  MQGMO-LOCK                  PIC S9(9) BINARY VALUE 512.
           10  MQGMO-UNLOCK                PIC S9(9) BINARY VALUE 1024.
           10  MQGMO-BROWSE-MSG-UNDER-CURSOR
                                           PIC S9(9) BINARY VALUE 2048.
           10  MQGMO-SYNCPOINT-IF-PERSISTENT
                                           PIC S9(9) BINARY VALUE 4096.
           10  MQGMO-FAIL-IF-QUIESCING     PIC S9(9) BINARY VALUE 8192.
           10  MQGMO-CONVERT               PIC S9(9) BINARY VALUE 16384.
           10  MQPMO-NONE                  PIC S9(9) BINARY VALUE 0.
           10  MQPMO-SYNCPOINT             PIC S9(9) BINARY VALUE 2.
           10  MQPMO-NO-SYNCPOINT          PIC S9(9) BINARY VALUE 4.
           10  MQPMO-DEFAULT-CONTEXT       PIC S9(9) BINARY VALUE 32.
           10  MQPMO-NEW-MSG-ID            PIC S9(9) BINARY VALUE 64.
           10  MQPMO-NEW-CORREL-ID         PIC S9(9) BINARY VALUE 128.
           10  MQPMO-PASS-IDENTITY-CONTEXT PIC S9(9) BINARY VALUE 256.
           10  MQPMO-PASS-ALL-CONTEXT      PIC S9(9) BINARY VALUE 512.
           10  MQPMO-SET-IDENTITY-CONTEXT  PIC S9(9) BINARY VALUE 1024.
           10  MQPMO-SET-ALL-CONTEXT       PIC S9(9) BINARY VALUE 2048.
           10  MQPMO-ALTERNATE-USER-AUTHORITY
                                           PIC S9(9) BINARY VALUE 4096.
           10  MQPMO-FAIL-IF-QUIESCING     PIC S9(9) BINARY VALUE 8192.
           10  MQPMO-NO-CONTEXT            PIC S9(9) BINARY VALUE 16384.
           10  MQPMO-LOGICAL-ORDER         PIC S9(9) BINARY VALUE 32768.
           10  MQOT-Q                      PIC S9(9) BINARY VALUE 1.
           10  MQOT-NAMELIST               PIC S9(9) BINARY VALUE 2.
           10  MQOT-PROCESS                PIC S9(9) BINARY VALUE 3.
           10  MQOT-Q-MGR                  PIC S9(9) BINARY VALUE 5.
           10  MQOT-CHANNEL                PIC S9(9) BINARY VALUE 6.
           10  MQOT-TOPIC                  PIC S9(9) BINARY VALUE 8.
           10  MQMT-REQUEST                PIC S9(9) BINARY VALUE 1.
           10  MQMT-REPLY                  PIC S9(9) BINARY VALUE 2.
           10  MQMT-REPORT                 PIC S9(9) BINARY VALUE 4.
           10  MQMT-DATAGRAM               PIC S9(9) BINARY VALUE 8.
           10  MQPER-NOT-PERSISTENT        PIC S9(9) BINARY VALUE 0.
           10  MQPER-PERSISTENT            PIC S9(9) BINARY VALUE 1.
           10  MQPER-PERSISTENCE-AS-Q-DEF  PIC S9(9) BINARY VALUE 2.
           10  MQWI-UNLIMITED              PIC S9(9) BINARY VALUE -1.
           10  MQEI-UNLIMITED              PIC S9(9) BINARY VALUE -1.
           10  MQCCSI-DEFAULT              PIC S9(9) BINARY VALUE 0.
           10  MQCCSI-Q-MGR                PIC S9(9) BINARY VALUE 0.
           10  MQENC-NATIVE                PIC S9(9) BINARY VALUE 785.
           10  MQHC-DEF-HCONN              PIC S9(9) BINARY VALUE 0.
           10  MQHC-UNUSABLE-HCONN         PIC S9(9) BINARY VALUE -1.
           10  MQHO-UNUSABLE-HOBJ          PIC S9(9) BINARY VALUE -1.
           10  MQFMT-NONE                  PIC X(8)  VALUE SPACES.
           10  MQFMT-STRING                PIC X(8)  VALUE 'MQSTR   '.
           10  MQFMT-TRIGGER               PIC X(8)  VALUE 'MQTRIG  '.
           10  MQFMT-DEAD-LETTER-HEADER    PIC X(8)  VALUE 'MQDEAD  '.
           10  MQMI-NONE                   PIC X(24) VALUE LOW-VALUES.
           10  MQCI-NONE                   PIC X(24) VALUE LOW-VALUES.
