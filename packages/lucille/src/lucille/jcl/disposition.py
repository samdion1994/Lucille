"""What a DD's ``DISP=`` says: its three parts, and the lasting use it names.

One place for the questions every reader of a DD asks, so the JCL lineage,
the scan, the agent tools, the floorplan and the job runner read a ``DISP``
the same way:

* :func:`parse_disposition` -- ``(status, normal, abnormal)`` as coded.
* :func:`effective_disposition` -- the same with z/OS's defaults filled in.
* :func:`disposition_role` -- ``"read"``, ``"write"`` or ``None`` from the
  status and the normal disposition alone.

A ``DISP`` says how a dataset is allocated, not what the program does with
it: ``SHR`` and ``OLD`` are a read here, and a caller that knows the
program's OPEN modes or the utility's own rules (a sort's ``SORTOUT``, an
IDCAMS ``REPRO OUTFILE``) decides from those first.
"""

from __future__ import annotations

from typing import NamedTuple

#: Statuses that allocate a dataset to write it.
WRITE_STATUSES = frozenset({"NEW", "MOD"})
#: Statuses that allocate an existing dataset (``OLD`` may also update it in
#: place, which DISP alone cannot tell).
READ_STATUSES = frozenset({"SHR", "OLD"})


class Disposition(NamedTuple):
    """The three subparameters of ``DISP=(status,normal,abnormal)``."""

    status: str
    normal: str
    abnormal: str


def parse_disposition(disposition: object) -> Disposition:
    """``(status, normal, abnormal)`` of a raw DISP value, upper-cased.

    Takes the string form ``"(NEW,CATLG,DELETE)"``, the list form
    ``["NEW", "CATLG", "DELETE"]`` and a bare ``"SHR"``.

    A coded DISP whose status is omitted (``DISP=(,CATLG,DELETE)``) has
    status ``NEW``, the JCL default. A DD with no DISP at all returns three
    empty strings, so a caller can tell "not stated" apart.
    """
    if not disposition:
        return Disposition("", "", "")
    if isinstance(disposition, (list, tuple)):
        tokens = [str(token).strip().upper() for token in disposition]
    else:
        tokens = [
            token.strip().upper()
            for token in str(disposition).strip().strip("()").split(",")
        ]
    tokens += [""] * (3 - len(tokens))
    return Disposition(tokens[0] or "NEW", tokens[1], tokens[2])


def effective_disposition(
    disposition: object, *, temporary: bool = False
) -> Disposition:
    """The DISP z/OS acts on: :func:`parse_disposition` with every default
    filled in.

    No DISP is ``NEW``. An omitted normal disposition is ``DELETE`` for a
    ``NEW`` dataset and ``KEEP`` for an existing one (``OLD``, ``SHR``,
    ``MOD``); ``KEEP`` on a *temporary* (``&&``) dataset is ``PASS``, so a
    passed temporary read with a bare ``DISP=SHR`` stays for later steps.
    An omitted abnormal disposition is the normal one.
    """
    status, normal, abnormal = parse_disposition(disposition)
    status = status or "NEW"
    if not normal:
        if status == "NEW":
            normal = "DELETE"
        else:
            normal = "PASS" if temporary else "KEEP"
    return Disposition(status, normal, abnormal or normal)


def disposition_role(status: str, normal: str, *, kept: bool = False) -> str | None:
    """``"write"``, ``"read"`` or ``None`` (not a lasting use) for a DISP.

    A normal disposition of ``DELETE`` deletes the dataset: it must run after
    the job that created it, so it counts as a read, whatever the status --
    the IEFBR14 ``DISP=(MOD,DELETE)`` clean-up idiom is not a write.
    A scratch dataset counts as neither: ``(NEW,DELETE)``, a ``NEW`` dataset
    whose normal disposition is omitted (``DISP=NEW``, ``(NEW,,DELETE)``;
    z/OS deletes it at step end), and ``(NEW,PASS)`` unless a later DD of
    the job keeps or catalogs it (*kept*), as z/OS deletes an unkept passed
    dataset at job end (#442).
    """
    if normal == "DELETE":
        return None if status == "NEW" else "read"
    if status == "NEW" and (not normal or (normal == "PASS" and not kept)):
        return None
    if status in WRITE_STATUSES:
        return "write"
    if status in READ_STATUSES:
        return "read"
    return None
