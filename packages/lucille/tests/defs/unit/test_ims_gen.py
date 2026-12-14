"""IMS system definition APPLCTN / TRANSACT macros (`lucille.defs`)."""

from lucille.defs.api import ImsTransactionDefinition, parse_ims_transactions


def test_each_transact_runs_the_psb_of_the_applctn_before_it():
    source = (
        "         APPLCTN PSB=ACCTINQ,PGMTYPE=TP\n"
        "         TRANSACT CODE=(ACCTINQ,ACCTIN2)\n"
        "         APPLCTN GPSB=ACCTUPD\n"
        "         TRANSACT CODE=ACCTUPD,SPA=(80,STRAN)\n"
        "         APPLCTN PGMTYPE=BATCH\n"
        "         TRANSACT CODE=ORPHAN\n"
    )
    assert parse_ims_transactions(source) == [
        ImsTransactionDefinition("ACCTINQ", "ACCTINQ", 0, 2),
        ImsTransactionDefinition("ACCTIN2", "ACCTINQ", 0, 2),
        ImsTransactionDefinition("ACCTUPD", "ACCTUPD", 80, 4),
    ]


def test_applications_carry_their_region_and_codes():
    from lucille.defs.api import parse_ims_applications

    source = (
        "         APPLCTN PSB=ACCTINQ,PGMTYPE=TP\n"
        "         TRANSACT CODE=(ACCTINQ,ACCTIN2)\n"
        "         APPLCTN GPSB=FAST,FPATH=YES\n"
        "         APPLCTN PSB=NIGHT,PGMTYPE=(BATCH,1)\n"
        "         APPLCTN PGMTYPE=BATCH\n"
    )
    found = [
        (a.program, a.region, a.transactions) for a in parse_ims_applications(source)
    ]
    assert found == [
        ("ACCTINQ", "MPP", ("ACCTINQ", "ACCTIN2")),
        ("FAST", "IFP", ()),
        ("NIGHT", "BMP", ()),
    ]


def test_a_commented_applctn_is_no_system_definition():
    from lucille.defs.api import looks_like_ims_system_definition as looks

    assert looks("APP1     APPLCTN PSB=X\n")
    assert looks("         APPLCTN PSB=X\n")
    assert not looks("* APPLCTN PSB=OLD,PGMTYPE=TP\n         CSECT\n")
    assert not looks(".* APPLCTN PSB=OLD\n")
    assert not looks("*        APPLCTN PSB=OLD\n")
