      * The symbolic maps of BANKSET (bms/BANKSET.bms).
       01  SIGNMAPI.
           02  FILLER PIC X(12).
           02  USERIDL    COMP  PIC  S9(4).
           02  USERIDF    PICTURE X.
           02  FILLER REDEFINES USERIDF.
             03 USERIDA    PICTURE X.
           02  USERIDI  PIC X(8).
           02  PASSWDL    COMP  PIC  S9(4).
           02  PASSWDF    PICTURE X.
           02  FILLER REDEFINES PASSWDF.
             03 PASSWDA    PICTURE X.
           02  PASSWDI  PIC X(8).
           02  MSGL    COMP  PIC  S9(4).
           02  MSGF    PICTURE X.
           02  FILLER REDEFINES MSGF.
             03 MSGA    PICTURE X.
           02  MSGI  PIC X(40).
       01  SIGNMAPO REDEFINES SIGNMAPI.
           02  FILLER PIC X(12).
           02  FILLER PICTURE X(3).
           02  USERIDO  PIC X(8).
           02  FILLER PICTURE X(3).
           02  PASSWDO  PIC X(8).
           02  FILLER PICTURE X(3).
           02  MSGO  PIC X(40).
       01  MENUMAPI.
           02  FILLER PIC X(12).
           02  UNAMEL    COMP  PIC  S9(4).
           02  UNAMEF    PICTURE X.
           02  FILLER REDEFINES UNAMEF.
             03 UNAMEA    PICTURE X.
           02  UNAMEI  PIC X(20).
       01  MENUMAPO REDEFINES MENUMAPI.
           02  FILLER PIC X(12).
           02  FILLER PICTURE X(3).
           02  UNAMEO  PIC X(20).
