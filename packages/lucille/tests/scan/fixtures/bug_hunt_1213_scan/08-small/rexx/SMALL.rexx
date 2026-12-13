/* REXX */
parse arg lib
y = XRANGE('A', 'Z')
"ALLOC FI(INDD) DA('PROD.IN.A' 'PROD.IN.B') SHR REUSE"
"DELETE 'PROD.OLD.FILE'"
"SUBMIT '"lib"(JOBA)'"
address ispexec
"VGET (X)"
address
"CALL 'PROD.LOAD(PGMQ)'"
