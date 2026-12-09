       01  JMAPI.
           02  FILLER PIC X(12).
           02  AMTL    COMP  PIC  S9(4).
           02  AMTF    PICTURE X.
           02  FILLER REDEFINES AMTF.
             03 AMTA    PICTURE X.
           02  AMTI  PIC X(7).
           02  MSGL    COMP  PIC  S9(4).
           02  MSGF    PICTURE X.
           02  FILLER REDEFINES MSGF.
             03 MSGA    PICTURE X.
           02  MSGI  PIC X(40).
       01  JMAPO REDEFINES JMAPI.
           02  FILLER PIC X(12).
           02  FILLER PICTURE X(3).
           02  AMTO  PIC X(7).
           02  FILLER PICTURE X(3).
           02  MSGO  PIC X(40).
