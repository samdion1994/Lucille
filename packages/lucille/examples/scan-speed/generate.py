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
    first_job, last_job = 241, 1226
    for number in range(first_job, last_job + 1):
        ordinal = number - first_job
        proc = (number - 1) % 799 + 1
        job_count = last_job - first_job + 1
        previous = first_job + (ordinal - 1) % job_count
        previous2 = first_job + (ordinal - 2) % job_count
        lines = [
            f"//JOB{number:03d} JOB (SCAN),'SCALE {number:04d}',CLASS=A,MSGCLASS=X",
            "//JCLLIB ORDER=(SPEED.PROCLIB)",
            "//  SET ENV=@ENV@",
            "//  SET HLQ=SCAN",
            f"//STEP01 EXEC PRC{proc:04d},ENV=&ENV,HLQ=&HLQ",
            "//STEP02 EXEC PGM=SP00001",
        ]
        for dd_number in range(1, 7):
            dsn = f"APP.MASTER.JOB{number:04d}.SEG{dd_number:02d}"
            lines.append(f"//IN{dd_number:02d} DD DSN={dsn},DISP=SHR")
        for dsn_number in range(1, 4):
            dsn = f"APP.MASTER.JOB{number:04d}.OUT{dsn_number:02d}"
            lines.append(f"//OUTFILE DD DSN={dsn},DISP=MOD")
        if ordinal < 744:
            dsn = f"APP.MASTER.JOB{number:04d}.SEG07"
            lines.append(f"//IN07 DD DSN={dsn},DISP=SHR")
        else:
            lines.append("//IN07 DD DUMMY")
        if ordinal < 287:
            dsn = f"APP.MASTER.JOB{number:04d}.OUT04"
            lines.append(f"//OUTFILE DD DSN={dsn},DISP=MOD")

        lines.extend(
            [
                "//STEP03 EXEC PGM=SP00002",
                f"//SYSUT1 DD DSN=APP.OUTPUT.JOB{previous:04d}.DATA,DISP=SHR",
            ]
        )
        if ordinal < 258:
            lines.append(
                f"//SYSUT1 DD DSN=APP.OUTPUT.JOB{previous2:04d}.DATA,DISP=SHR"
            )
        lines.append(
            f"//SYSUT2 DD DSN=APP.OUTPUT.JOB{number:04d}.DATA,"
            "DISP=(NEW,CATLG,DELETE)"
        )
        if ordinal < 5:
            lines.append(
                f"//EXTRA DD DSN=APP.OUTPUT.JOB{number:04d}.AUX,"
                "DISP=(NEW,CATLG,DELETE)"
            )
        lines.extend(
            [
                f"//STEP04 EXEC PGM=PLS{ordinal % 110 + 1:04d}",
                f"//STEP05 EXEC PGM=ASM{ordinal % 50 + 1:04d}",
            ]
        )
        if ordinal < 588:
            lines.append(f"//STEP06 EXEC PGM=SP{ordinal % 390 + 1:05d}")
        lines.append("//")
        _write(directory / f"JOB{number:03d}.jcl", "\n".join(lines) + "\n")


def _proc_use_counts() -> tuple[set[int], set[int], set[int]]:
    double_use = set(range(1, 428))
    single_use = set(range(428, 800))
    access_extra = set(range(428, 749))
    dependency_extra = set(range(1, 144)) | set(range(428, 798))
    archive_extra = set(range(1, 348)) | set(range(428, 800))
    if len(access_extra & single_use) != 321:
        raise RuntimeError("unexpected PROC use distribution for access fixture")
    if len(dependency_extra & double_use) != 143:
        raise RuntimeError("unexpected PROC use distribution for dependency fixture")
    if len(dependency_extra & single_use) != 370:
        raise RuntimeError("unexpected PROC use distribution for dependency fixture")
    if len(archive_extra & double_use) != 347:
        raise RuntimeError("unexpected PROC use distribution for output fixture")
    if len(archive_extra & single_use) != 372:
        raise RuntimeError("unexpected PROC use distribution for output fixture")
    return access_extra, dependency_extra, archive_extra


def _procs() -> None:
    directory = ROOT / "jcl" / "scan-speed" / "proclib"
    access_extra, dependency_extra, archive_extra = _proc_use_counts()
    for number in range(1, 800):
        name = f"PRC{number:04d}"
        lines = [
            f"//{name} PROC HLQ=SCAN,ENV=PROD",
            "//SORT     EXEC PGM=SORT",
            "//SORTIN   DD DSN=&HLQ..&ENV..INPUT,DISP=SHR",
            "//SORTOUT  DD DSN=&&SORTED,DISP=(NEW,PASS),",
            "//            DCB=(RECFM=FB,LRECL=80)",
        ]
        for dd_number in range(1, 6):
            dsn = f"APP.MASTER.{name}.REF{dd_number:02d}"
            lines.append(f"//REF{dd_number:02d} DD DSN={dsn},DISP=SHR")
        if number in access_extra:
            dsn = f"APP.MASTER.{name}.REF06"
            lines.append(f"//REF06 DD DSN={dsn},DISP=SHR")
        lines.append(f"//INREF01 DD DSN=APP.INPUT.{name}.INDEX01,DISP=SHR")
        if number in dependency_extra:
            lines.append(f"//INREF02 DD DSN=APP.INPUT.{name}.INDEX02,DISP=SHR")
        if number in archive_extra:
            lines.append(
                f"//ARCHIVE DD DSN=APP.OUTPUT.{name}.DATA,"
                "DISP=(NEW,CATLG,DELETE)"
            )
        lines.extend(
            [
                "//SYSOUT   DD SYSOUT=*",
                "//SYSIN    DD *",
                "  SORT FIELDS=(1,8,CH,A)",
                "/*",
                "//CHECK    EXEC PGM=SP00003",
                "//CHECKOUT DD SYSOUT=*",
                "//         PEND",
            ]
        )
        _write(directory / f"{name}.jcl", "\n".join(lines) + "\n")


def _copy_statement(member: str, replacement: str) -> str:
    return (
        f"       COPY {member} REPLACING =={member}-RECORD== "
        f"BY =={replacement}==."
    )


def _calls(number: int) -> list[str]:
    group_start = ((number - 1) // 10) * 10 + 1
    group_end = min(group_start + 9, 390)
    calls = [
        f"           CALL 'SP{target:05d}'."
        for offset in range(1, 8)
        if (target := number + offset) <= group_end
    ]
    calls.extend(
        f"           CALL '{name}'."
        for name in (
            "CEE3ABD",
            "CEEDATE",
            "CEE3DLY",
            "CEE3RPH",
            "DFHEI1",
            "DSNALI",
            "CSQBRST",
        )
    )
    if number <= 115:
        calls.append("           CALL 'CEE3AB2'.")
    calls.extend(
        f"           CALL 'EXT{number:03d}{call_number:02d}'."
        for call_number in range(1, 31)
    )
    if number <= 60:
        calls.append(f"           CALL 'EXT{number:03d}31'.")
    return calls


def _sql_lines(number: int) -> list[str]:
    lines: list[str] = []
    if number <= 151:
        cursor = f"C{number:05d}"
        table = f"APPDATA.T{number:05d}"
        lines.extend(
            [
                "           EXEC SQL",
                f"               DECLARE {cursor} CURSOR FOR",
                f"                   SELECT ID FROM {table}",
                "           END-EXEC.",
                f"           EXEC SQL OPEN {cursor} END-EXEC.",
                f"           EXEC SQL FETCH {cursor} INTO :WS-VALUE END-EXEC.",
                f"           EXEC SQL CLOSE {cursor} END-EXEC.",
            ]
        )
    elif number <= 309:
        table = f"APPDATA.T{number:05d}"
        lines.extend(
            [
                "           EXEC SQL SELECT ID INTO :WS-VALUE",
                f"               FROM {table} END-EXEC.",
            ]
        )
    if number <= 123:
        table = f"APPDATA.T{number:05d}"
        lines.extend(
            [
                f"           EXEC SQL UPDATE {table}",
                "               SET FLAG='Y' WHERE ID=:WS-VALUE END-EXEC.",
            ]
        )
    return lines


def _cobol_program(number: int, copies: list[str], cics_reads: int) -> str:
    name = f"SP{number:05d}"
    lines = [
        "       IDENTIFICATION DIVISION.",
        f"       PROGRAM-ID. {name}.",
    ]
    if number == 1:
        lines.extend(
            [
                "       ENVIRONMENT DIVISION.",
                "       INPUT-OUTPUT SECTION.",
                "       FILE-CONTROL.",
            ]
        )
        for dd_number in range(1, 8):
            lines.append(
                f"           SELECT INFILE{dd_number:02d} ASSIGN TO IN{dd_number:02d}."
            )
        lines.append("           SELECT OUTFILE ASSIGN TO OUTFILE.")
    lines.append("       DATA DIVISION.")
    if number == 1:
        lines.append("       FILE SECTION.")
        for dd_number in range(1, 8):
            lines.extend(
                [
                    f"       FD  INFILE{dd_number:02d}.",
                    f"       01  INREC{dd_number:02d} PIC X(80).",
                ]
            )
        lines.extend(["       FD  OUTFILE.", "       01  OUTREC PIC X(80)."])
    lines.extend(["       WORKING-STORAGE SECTION.", "       01  WS-VALUE PIC X(16)."])
    lines.extend(copies)
    lines.extend(["       PROCEDURE DIVISION.", "       MAIN-PROCESS."])
    if number <= 296:
        lines.append(f"           ENTRY 'E{number:05d}'.")
    if number == 1:
        lines.extend(
            [
                "           OPEN INPUT INFILE01 INFILE02 INFILE03.",
                "           OPEN INPUT INFILE04 INFILE05 INFILE06.",
                "           OPEN INPUT INFILE07.",
                "           OPEN EXTEND OUTFILE.",
                "           READ INFILE01 AT END CONTINUE END-READ.",
                "           WRITE OUTREC FROM INREC01.",
            ]
        )
    for read_number in range(1, cics_reads + 1):
        file_name = f"CF{number:03d}{read_number:02d}"
        lines.append(
            "           EXEC CICS READ "
            f"FILE('{file_name}') INTO(WS-VALUE) END-EXEC."
        )
    mapset = f"BM{(number - 1) % 185 + 1:04d}"
    lines.append(
        f"           EXEC CICS SEND MAP('{mapset}') MAPSET('{mapset}') END-EXEC."
    )
    if number % 2 == 0:
        lines.extend(
            [
                f"           EXEC CICS RECEIVE MAP('{mapset}')",
                f"               MAPSET('{mapset}') INTO(WS-VALUE) END-EXEC.",
            ]
        )
    lines.extend(_calls(number))
    lines.extend(_sql_lines(number))
    lines.append("           GOBACK.")
    return "\n".join(lines) + "\n"


def _cobol() -> None:
    programs = ROOT / "cobol" / "scan-speed" / "programs"
    copybooks = ROOT / "cobol" / "scan-speed" / "copybooks"
    next_copybook = 1
    for number in range(1, 2181):
        member = f"SC{number:05d}"
        field = f"{member}-RECORD"
        if number <= 12:
            copy_text = f"       01 {field} PIC X(16).\n"
        else:
            nested = [
                _copy_statement(
                    f"SC{shared:05d}", f"{member}-BASE{shared:02d}"
                )
                for shared in range(1, 13)
            ]
            copy_text = "\n".join(
                [*nested, f"       01 {field} PIC X(16)."]
            ) + "\n"
        _write(copybooks / f"{member}.cpy", copy_text)

    for number in range(1, 391):
        names: list[str] = []
        if number <= 384:
            copy_count = 6 if number <= 260 else 5
            for _ in range(copy_count):
                names.append(f"SC{next_copybook:05d}")
                next_copybook += 1
        else:
            names = [f"SC{member:05d}" for member in range(1, 6)]
        support = [
            f"SC{member:05d}"
            for member in range(1, 13)
            if f"SC{member:05d}" not in names
        ][:6]
        copies = [f"       COPY {member}." for member in names]
        copies.extend(
            _copy_statement(member, f"SP{number:05d}-BASE{index:02d}")
            for index, member in enumerate(support, 1)
        )
        cics_reads = 0 if number == 1 else (9 if number <= 283 else 8)
        text = _cobol_program(number, copies, cics_reads)
        _write(programs / f"SP{number:05d}.cbl", text)
    if next_copybook != 2181:
        raise RuntimeError(f"generated {next_copybook - 1} copybooks, expected 2180")


def _pl1() -> None:
    programs = ROOT / "pl1" / "scan-speed" / "programs"
    includes = ROOT / "pl1" / "scan-speed" / "include"
    for number in range(1, 25):
        name = f"PLINC{number:02d}"
        _write(includes / f"{name}.inc", f"DCL {name}REC CHAR(16);\n")
    for number in range(1, 111):
        name = f"PLS{number:04d}"
        include_names = [f"PLINC{item:02d}" for item in range(1, 25)]
        include_names.extend(f"EXTINC{item:03d}" for item in range(1, 19))
        if number <= 63:
            include_names.append(f"EXTINC{number + 100:03d}")
        lines = [f"%INCLUDE {member};" for member in include_names]
        lines.extend(
            [
                f"{name}: PROC;",
                f"  CALL SP{(number - 1) % 390 + 1:05d};",
                f"END {name};",
            ]
        )
        _write(programs / f"{name}.pli", "\n".join(lines) + "\n")


def _assembler() -> None:
    directory = ROOT / "asm" / "scan-speed"
    for number in range(1, 51):
        name = f"ASM{number:04d}"
        text = f"""{name}    CSECT
         USING *,15
         STM   14,12,12(13)
         LR    12,15
         CALL  SP00001
         BR    14
         END   {name}
"""
        _write(directory / f"{name}.asm", text)


def _screens() -> None:
    bms = ROOT / "mock" / "scan-speed" / "bms"
    for number in range(1, 186):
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
call 'SP00001'
say 'Processing' dataset
exit 0
"""
        _write(directory / f"RX{number:04d}.rexx", text)


def main() -> None:
    _jobs()
    _procs()
    _cobol()
    _pl1()
    _assembler()
    _screens()
    _rexx()
    print("Generated 986 jobs, 799 PROCs, 390 COBOL programs, 2180 copybooks,")
    print("110 PL/I programs, 24 PL/I includes, 50 assembler members,")
    print("185 BMS maps, 118 MFS members, and 16 REXX execs.")


if __name__ == "__main__":
    main()