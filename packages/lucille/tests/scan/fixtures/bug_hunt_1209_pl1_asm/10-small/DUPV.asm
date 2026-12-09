         MACRO
         LOGIT
         CALL  LOGGER
         MEND
         CSECT
         CALL  SUBR1
REALNAME CSECT
         CALL  SUBR2
         DC    2V(DUPSUB)
         DC    A(0),V(OKSUB)
         END
