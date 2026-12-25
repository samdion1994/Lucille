"""Generate the scale fixture in the examples application.

The counts top up the example tree's most recent scan to the enterprise-scale
mix documented in examples/README.md. Generated names use dedicated prefixes
so this script can be rerun without replacing hand-written samples.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _jobs() -> None:
    directory = ROOT / "jcl" / "scan-speed"
    for number in range(241, 1188):
        proc = (number - 1) % 799 + 1
        program = (number - 1) % 390 + 1
        text = f"""//JOB{number:03d} JOB (SCAN),'SCALE {number:04d}',CLASS=A,MSGCLASS=X
//JCLLIB ORDER=(SPEED.PROCLIB)
//  SET ENV=@ENV@
//  SET HLQ=SCAN
//STEP01 EXEC PRC{proc:04d},ENV=&ENV,HLQ=&HLQ
//STEP02 EXEC PGM=SP{program:05d}
//INPUT   DD DSN=&HLQ..&ENV..INPUT.D{number:04d},DISP=SHR
//OUTPUT  DD DSN=&HLQ..&ENV..OUTPUT.D{number:04d},DISP=(NEW,CATLG,DELETE),
//          UNIT=SYSDA,SPACE=(TRK,(10,5),RLSE)
//SYSIN   DD *
  SORT FIELDS=(1,8,CH,A)
/*
//"""
        _write(directory / f"JOB{number:03d}.jcl", text)


def _procs() -> None:
    directory = ROOT / "jcl" / "scan-speed" / "proclib"
    for number in range(1, 800):
        name = f"PRC{number:04d}"
        text = f"""//{name} PROC HLQ=SCAN,ENV=PROD
//SORT     EXEC PGM=SORT
//SORTIN   DD DSN=&HLQ..&ENV..INPUT,DISP=SHR
//SORTOUT  DD DSN=&&SORTED,DISP=(NEW,PASS),
//            DCB=(RECFM=FB,LRECL=80)
//SYSOUT   DD SYSOUT=*
//SYSIN    DD *
  SORT FIELDS=(1,8,CH,A)
/*
//         PEND
"""
        _write(directory / f"{name}.jcl", text)


def _cobol() -> None:
    programs = ROOT / "cobol" / "scan-speed" / "programs"
    copybooks = ROOT / "cobol" / "scan-speed" / "copybooks"
    next_copybook = 1
    for number in range(1, 391):
        names: list[str] = []
        if number <= 384:
            copy_count = 6 if number <= 260 else 5
            for _ in range(copy_count):
                member = f"SC{next_copybook:05d}"
                field = f"CP{next_copybook:05d}-RECORD"
                _write(
                    copybooks / f"{member}.cpy",
                    f"       01 {field} PIC X(16).\n",
                )
                names.append(member)
                next_copybook += 1
        else:
            names = [f"SC{member:05d}" for member in range(1, 6)]
        copies = "\n".join(f"       COPY {member}." for member in names)
        text = f"""       IDENTIFICATION DIVISION.
       PROGRAM-ID. SP{number:05d}.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
{copies}
       PROCEDURE DIVISION.
           GOBACK.
"""
        _write(programs / f"SP{number:05d}.cbl", text)
    if next_copybook != 2181:
        raise RuntimeError(f"generated {next_copybook - 1} copybooks, expected 2180")


def _assembler() -> None:
    directory = ROOT / "asm" / "scan-speed"
    for number in range(1, 51):
        name = f"ASM{number:04d}"
        text = f"""{name}    CSECT
         USING *,15
         STM   14,12,12(13)
         LR    12,15
         BR    14
         END   {name}
"""
        _write(directory / f"{name}.asm", text)


def _screens() -> None:
    bms = ROOT / "mock" / "scan-speed" / "bms"
    for number in range(1, 121):
        mapset = f"BM{number:04d}"
        text = f"""{mapset}   DFHMSD TYPE=MAP,MODE=INOUT,LANG=COBOL,STORAGE=AUTO,TIOAPFX=YES
{mapset}   DFHMDI SIZE=(24,80),LINE=1,COLUMN=1
FLD{number:04d}   DFHMDF POS=(1,1),LENGTH=79,ATTRB=(ASKIP,BRT)
         DFHMSD TYPE=FINAL
"""
        _write(bms / f"{mapset}.bms", text)

    mfs = ROOT / "mock" / "scan-speed" / "mfs"
    for number in range(1, 119):
        text = f"""FMT{number:04d} FMT
  DEV TYPE=3270,FEAT=IGNORE
  DPAGE=PAGE{number:04d}
PAGE{number:04d} DPAGE
  DFLD FLD{number:04d},POS=(1,1),LTH=79
MSG{number:04d} MSG TYPE=INPUT
  SEG SEG{number:04d}
SEG{number:04d} SEG
  MFLD FLD{number:04d}
"""
        _write(mfs / f"MF{number:04d}", text)


def _rexx() -> None:
    directory = ROOT / "rexx" / "scan-speed"
    for number in range(1, 17):
        text = f"""/* REXX: scale fixture {number:02d} */
parse arg dataset
if dataset = '' then dataset = 'SCAN.PROD.INPUT'
say 'Processing' dataset
exit 0
"""
        _write(directory / f"RX{number:04d}.rexx", text)


def main() -> None:
    _jobs()
    _procs()
    _cobol()
    _assembler()
    _screens()
    _rexx()
    print("Generated 947 jobs, 799 PROCs, 390 programs, 2180 copybooks,")
    print("50 assembler members, 120 BMS maps, 118 MFS members, and 16 REXX execs.")


if __name__ == "__main__":
    main()
