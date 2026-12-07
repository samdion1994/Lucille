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
