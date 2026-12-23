"""Dataflow lineage (``graph.lineage``) and queries for datasets, VSAMs, DB2
tables and IMS databases/segments.

Built from ``scan.data_relations`` (schema 12) with a fallback to
:func:`lucille.scan.api.derive_relations` for older scan databases or synthetic
scans. The graph payload carries compact indexed ``stores`` and directed
``edges`` so the UI (``ui/97-lineage.js``), ``lu floorplan query <map>
lineage <store>`` and ``GET /api/lineage`` share one model.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from lucille.jcl import api as jcl_api
from lucille.scan import api as scan_api
from lucille.workspace.floorplan.scan_data import ScanData, ScanFile

_CRUD_KIND_MAP = {
    "dataset": scan_api.STORE_DATASET,
    "table": scan_api.STORE_DB2,
    "ims_segment": scan_api.STORE_IMS_SEGMENT,
}
_VSAM_WORDS = frozenset({"VSAM", "KSDS", "ESDS", "RRDS", "LDS", "AIX"})


def _snapshot(
    scan: ScanData,
) -> tuple[dict[int, scan_api.RelationFile], list[scan_api.RelationConn]]:
    """The scan's files and links as the relation derivation reads them."""
    files = {
        f.id: scan_api.RelationFile(
            id=f.id,
            path=f.path,
            language=f.language,
            kind=f.kind,
            name=f.name,
            error=f.error,
            defines=f.defines,
            traits=f.traits,
        )
        for f in scan.files
    }
    conns = [
        scan_api.RelationConn(
            source_file_id=link.source_id,
            source_name=link.source_name,
            source_kind=link.source_kind
            or (files[link.source_id].kind if link.source_id in files else ""),
            type=link.type,
            target_name=link.target_name,
            target_kind=link.target_kind,
            target_file_id=link.target_id,
            resolution=link.resolution,
            line=link.line,
            detail=link.detail,
            derived=link.derived
            or link.type in ("COBOL_DATASET_READS", "COBOL_DATASET_WRITES"),
        )
        for link in scan.links
    ]
    return files, conns


def _relations_for_scan(scan: ScanData) -> list[scan_api.DataRelation]:
    """Use stored ``data_relations`` when present; derive from links otherwise."""
    if scan.data_relations:
        return [
            scan_api.DataRelation(
                source_name=r.source_name,
                source_kind=r.source_kind,
                target_name=r.target_name,
                target_kind=r.target_kind,
                program=r.program,
                program_file_id=r.program_file_id,
                job=r.job,
                job_file_id=r.job_file_id,
                step=r.step,
                via=r.via,
                confidence=r.confidence,
                detail=dict(r.detail),
            )
            for r in scan.data_relations
        ]
    return scan_api.derive_relations(*_snapshot(scan))


def _store_refs(graph: dict[str, Any]) -> dict[tuple[str, str], str]:
    """Map ``(store_name, kind_group)`` to its floorplan card ref."""
    refs: dict[tuple[str, str], str] = {}
    for entry in (graph.get("crud") or {}).get("stores") or []:
        name = str(entry.get("name") or "").upper()
        ref = str(entry.get("ref") or "")
        kind = _CRUD_KIND_MAP.get(str(entry.get("kind") or ""), "")
        if name and ref:
            refs.setdefault((name, kind), ref)
            refs.setdefault((name, ""), ref)
    for node in graph.get("nodes") or []:
        if node.get("dataset"):
            dsn = str(node["dataset"]).upper()
            refs[(dsn, scan_api.STORE_DATASET)] = "n:" + node["id"]
            refs[(dsn, scan_api.STORE_VSAM)] = "n:" + node["id"]
    return refs


def _ref_for(refs: dict[tuple[str, str], str], name: str, kind: str) -> str:
    if kind == scan_api.STORE_VSAM:
        return (
            refs.get((name, scan_api.STORE_VSAM))
            or refs.get((name, scan_api.STORE_DATASET))
            or refs.get((name, ""), "")
        )
    found = refs.get((name, kind)) or refs.get((name, ""), "")
    if not found and kind == scan_api.STORE_IMS_SEGMENT:
        # DBD.SEGMENT (a shared segment's DBD known), SEGMENT@PROGRAM (not)
        # the owner first: a path owner (SEG@app1/W.cbl) holds dots too
        seg = name.split("@", 1)[0].rsplit(".", 1)[-1]
        if seg != name:
            found = refs.get((seg, kind)) or refs.get((seg, ""), "")
    return found


def _is_vsam_name(name: str) -> bool:
    return any(part in _VSAM_WORDS for part in name.upper().split("."))


def _stores_from_relations(
    relations: list[scan_api.DataRelation],
) -> tuple[set[tuple[str, str]], set[str], dict[str, str], dict[str, list[str]]]:
    stores: set[tuple[str, str]] = set()
    vsam_names: set[str] = set()
    dbd_by_seg: dict[str, str] = {}
    cics_by_ds: dict[str, list[str]] = defaultdict(list)
    for r in relations:
        for name, kind, dbd_key, cics_key in (
            (r.source_name, r.source_kind, "source_dbd", "source_cics_file"),
            (r.target_name, r.target_kind, "target_dbd", "target_cics_file"),
        ):
            stores.add((name, kind))
            if kind == scan_api.STORE_VSAM:
                vsam_names.add(name)
            if r.detail.get(dbd_key):
                dbd_by_seg.setdefault(name, str(r.detail[dbd_key]))
            if r.detail.get(cics_key) and kind == scan_api.STORE_VSAM:
                cf = str(r.detail[cics_key])
                if cf not in cics_by_ds[name]:
                    cics_by_ds[name].append(cf)
    return stores, vsam_names, dbd_by_seg, cics_by_ds


def _add_dataset_stores(
    graph: dict[str, Any],
    stores: set[tuple[str, str]],
    vsam_names: set[str],
    cics_by_ds: dict[str, list[str]],
) -> None:
    for ds in graph.get("datasets") or []:
        name = str(ds.get("name") or "").upper()
        if not name:
            continue
        cfs = [str(c).upper() for c in (ds.get("cics_files") or ()) if c]
        for cf in cfs:
            if cf not in cics_by_ds[name]:
                cics_by_ds[name].append(cf)
        is_vsam = name in vsam_names or bool(cfs) or _is_vsam_name(name)
        kind = scan_api.STORE_VSAM if is_vsam else scan_api.STORE_DATASET
        if (name, scan_api.STORE_VSAM) not in stores and (
            name,
            scan_api.STORE_DATASET,
        ) not in stores:
            stores.add((name, kind))


def _add_crud_stores(
    graph: dict[str, Any],
    stores: set[tuple[str, str]],
    vsam_names: set[str],
    segments: set[str] | None = None,
) -> None:
    """The CRUD matrix's stores. With *segments* (the IMS segment stores the
    scan's DL/I calls use, named as the relations name them) those replace
    the CRUD's IMS entries, which key a segment by its bare name whatever
    DBD the call named: a bare ``SEG`` beside ``DB1.SEG`` is then a real
    unresolved use, never an alias of the qualified one."""
    if segments is not None:
        stores.update((name, scan_api.STORE_IMS_SEGMENT) for name in segments)
    for entry in (graph.get("crud") or {}).get("stores") or []:
        name = str(entry.get("name") or "").upper()
        raw_kind = str(entry.get("kind") or "")
        if not name:
            continue
        kind = _CRUD_KIND_MAP.get(raw_kind, raw_kind)
        if kind == scan_api.STORE_IMS_SEGMENT and segments is not None:
            continue
        if kind == scan_api.STORE_DATASET:
            if (name, scan_api.STORE_VSAM) in stores:
                continue
            if name in vsam_names or _is_vsam_name(name):
                kind = scan_api.STORE_VSAM
        if kind in scan_api.STORE_KINDS:
            stores.add((name, kind))


def _collect_stores(
    graph: dict[str, Any],
    relations: list[scan_api.DataRelation],
    segments: set[str] | None = None,
) -> tuple[list[tuple[str, str]], dict[str, str], dict[str, list[str]]]:
    """Every ``(name, kind)`` store: all stores participating in *relations*,
    plus standalone stores from ``graph.crud`` and ``graph.datasets`` (IMS
    segments from *segments* when the scan has links)."""
    stores, vsam_names, dbd_by_seg, cics_by_ds = _stores_from_relations(relations)
    _add_dataset_stores(graph, stores, vsam_names, cics_by_ds)
    _add_crud_stores(graph, stores, vsam_names, segments)
    return sorted(stores), dbd_by_seg, cics_by_ds


def _file_ref(by_id: dict[int, ScanFile], file_id: int | None) -> str:
    if file_id is None:
        return ""
    info = by_id.get(file_id)
    return f"f:{info.path}" if info is not None else ""


def build_lineage(graph: dict[str, Any], scan: ScanData) -> dict[str, Any]:
    """Build ``graph["lineage"]``: compact indexed stores and directed
    dataflow edges ready for the UI and query commands."""
    relations = _relations_for_scan(scan)
    by_id = {f.id: f for f in scan.files}
    refs = _store_refs(graph)
    segments = scan_api.segment_stores(*_snapshot(scan)) if scan.links else None
    stores, dbd_by_seg, cics_by_ds = _collect_stores(graph, relations, segments)
    index = {key: i for i, key in enumerate(stores)}
    # distinct neighbouring stores, not relations: two programs copying A to
    # B give B one predecessor
    preds: dict[int, set[int]] = defaultdict(set)
    succs: dict[int, set[int]] = defaultdict(set)
    edges: list[dict[str, Any]] = []
    for r in relations:
        s_idx = index.get((r.source_name, r.source_kind))
        t_idx = index.get((r.target_name, r.target_kind))
        if s_idx is None or t_idx is None:
            continue
        succs[s_idx].add(t_idx)
        preds[t_idx].add(s_idx)
        edge: dict[str, Any] = {
            "s": s_idx,
            "t": t_idx,
            "p": r.program,
            "pf": _file_ref(by_id, r.program_file_id),
            "j": r.job,
            "jf": _file_ref(by_id, r.job_file_id),
            "st": r.step,
            "v": r.via,
            "c": round(r.confidence, 2),
        }
        if r.detail:
            edge["d"] = r.detail
        edges.append(edge)
    store_rows: list[dict[str, Any]] = []
    for i, (name, kind) in enumerate(stores):
        row: dict[str, Any] = {
            "name": name,
            "kind": kind,
            "ref": _ref_for(refs, name, kind),
            "in": len(preds.get(i, ())),
            "out": len(succs.get(i, ())),
        }
        if kind == scan_api.STORE_IMS_SEGMENT and name in dbd_by_seg:
            row["dbd"] = dbd_by_seg[name]
        if name in cics_by_ds:
            row["cics_files"] = sorted(cics_by_ds[name])
        store_rows.append(row)
    return {"stores": store_rows, "edges": edges}


def _find_store_index(stores: list[dict[str, Any]], item: str) -> int | list[int]:
    wanted = item.strip()
    if not wanted:
        return []
    if wanted.startswith("s:") and wanted[2:].isascii() and wanted[2:].isdigit():
        idx = int(wanted[2:])
        return idx if idx < len(stores) else []
    upper = wanted.upper()
    clean = jcl_api.dataset_key(upper)
    exact = [
        i
        for i, s in enumerate(stores)
        if str(s["name"]).upper() in (upper, clean) or str(s.get("ref", "")) == wanted
    ]
    if not exact:
        exact = _find_segment(stores, upper)
    if len(exact) == 1:
        return exact[0]
    return exact


def _find_segment(stores: list[dict[str, Any]], upper: str) -> list[int]:
    """An IMS segment asked for by another spelling: ``DB1.SEG`` names the
    bare ``SEG`` of DB1 (its row's ``dbd``, or none recorded); a bare
    ``SEG`` names ``DB1.SEG``, the way a segment two DBDs define is stored,
    when no bare store has the name."""
    segs = [
        (i, str(s["name"]).upper(), str(s.get("dbd") or "").upper())
        for i, s in enumerate(stores)
        if s.get("kind") == scan_api.STORE_IMS_SEGMENT
    ]
    if "@" in upper:
        return []  # SEG@OWNER: an unresolved use, never another spelling
    if "." in upper:
        dbd, seg = upper.rsplit(".", 1)
        return [i for i, name, own in segs if name == seg and own in (dbd, "")]
    return [i for i, name, _ in segs if name.endswith("." + upper)]


def _edge_dict(
    rel: scan_api.DataRelation,
    edge_meta: dict[int, tuple[str, str]],
) -> dict[str, Any]:
    # by the relation itself: two job files may name the same job and step
    pf, jf = edge_meta.get(id(rel), ("", ""))
    out: dict[str, Any] = {
        "source": rel.source_name,
        "source_kind": rel.source_kind,
        "target": rel.target_name,
        "target_kind": rel.target_kind,
        "program": rel.program,
        "program_ref": pf,
        "job": rel.job,
        "job_ref": jf,
        "step": rel.step,
        "via": rel.via,
        "confidence": rel.confidence,
    }
    if rel.detail:
        out["detail"] = rel.detail
    return out


def lineage_of(
    graph: dict[str, Any],
    item: str,
    *,
    direction: str = "both",
    max_depth: int = 10,
) -> dict[str, Any]:
    """Query multi-hop predecessors and successors of store *item* in
    ``graph["lineage"]``."""
    data = graph.get("lineage") or {}
    stores: list[dict[str, Any]] = data.get("stores") or []
    raw_edges: list[dict[str, Any]] = data.get("edges") or []
    if not item.strip():
        return {"error": "name a dataset, VSAM, DB2 table or IMS segment"}
    found = _find_store_index(stores, item)
    if isinstance(found, list):
        if len(found) > 1:
            names = [f"s:{i} ({stores[i]['name']}, {stores[i]['kind']})" for i in found]
            return {
                "error": f"more than one store named {item!r}: {', '.join(names)};"
                " pick one by s:<index>"
            }
        return {"error": f"no store named {item!r} in data lineage"}
    center = stores[found]
    rels: list[scan_api.DataRelation] = []
    edge_meta: dict[int, tuple[str, str]] = {}
    for e in raw_edges:
        src, dst = stores[e["s"]], stores[e["t"]]
        rel = scan_api.DataRelation(
            source_name=src["name"],
            source_kind=src["kind"],
            target_name=dst["name"],
            target_kind=dst["kind"],
            program=str(e.get("p") or ""),
            job=str(e.get("j") or ""),
            step=str(e.get("st") or ""),
            via=str(e.get("v") or ""),
            confidence=float(e.get("c", 0.8)),
            detail=dict(e.get("d") or {}),
        )
        rels.append(rel)
        edge_meta[id(rel)] = (str(e.get("pf") or ""), str(e.get("jf") or ""))

    res = scan_api.lineage_from_relations(
        rels,
        center["name"],
        store_kind=center["kind"],
        max_depth=max_depth,
    )
    by_key = {(s["name"], s["kind"]): s for s in stores}
    show_up = direction in ("both", "upstream", "predecessors")
    show_down = direction in ("both", "downstream", "successors")
    up_edges = [_edge_dict(r, edge_meta) for r in res.upstream_edges] if show_up else []
    down_edges = (
        [_edge_dict(r, edge_meta) for r in res.downstream_edges] if show_down else []
    )
    all_edges = [*up_edges, *down_edges]
    programs = sorted({e["program"] for e in all_edges if e["program"]})
    jobs = sorted({e["job"] for e in all_edges if e["job"]})
    return {
        "store": center,
        "predecessors": [
            {
                "name": n.name,
                "kind": n.kind,
                "depth": n.depth,
                "ref": by_key.get((n.name, n.kind), {}).get("ref", ""),
            }
            for n in (res.predecessors if show_up else [])
        ],
        "successors": [
            {
                "name": n.name,
                "kind": n.kind,
                "depth": n.depth,
                "ref": by_key.get((n.name, n.kind), {}).get("ref", ""),
            }
            for n in (res.successors if show_down else [])
        ],
        "upstream_edges": up_edges,
        "downstream_edges": down_edges,
        "programs": programs,
        "jobs": jobs,
        "cycles": [list(c) for c in res.cycles],
    }
