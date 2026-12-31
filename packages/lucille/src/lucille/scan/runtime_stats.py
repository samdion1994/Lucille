"""Production runtime execution statistics ingestion and storage.

Imports CSV or JSON exports from SMF, CICS, JCL, or DB2 telemetry into the
scan database's ``runtime_stats`` table so downstream analyzers (such as
Floorplan heat maps and dead-code findings) can combine static structure with
production execution reality.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.core.db import DbConnection, has_table

logger = logging.getLogger(__name__)

ALLOWED_KINDS: frozenset[str] = frozenset(
    {"program", "transaction", "job", "table", "dataset"}
)

_NAME_KEYS: tuple[str, ...] = ("name", "program", "tran", "job")
_EXEC_KEYS: tuple[str, ...] = ("executions", "count", "runs")
_TARGET_SPLIT_RE = re.compile(r"[;,]")

RUNTIME_STATS_COLUMNS = (
    "name, kind, executions, avg_ms, cpu_ms, last_run,"
    " period_days, dynamic_targets, source"
)


@dataclass(frozen=True)
class RuntimeStatRow:
    """One normalized production runtime statistics record."""

    name: str
    kind: str
    executions: int
    avg_ms: float | None = None
    cpu_ms: float | None = None
    last_run: str = ""
    period_days: int | None = None
    dynamic_targets: tuple[str, ...] = ()
    source: str = ""


def _first_value(record: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in record and record[key] is not None:
            val = record[key]
            if not (isinstance(val, str) and not val.strip()):
                return val
    return None


def _parse_int(value: Any, field: str, row_label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{row_label}: invalid integer for '{field}': {value!r}")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        try:
            parsed = int(text)
        except ValueError as exc:
            raise ValueError(
                f"{row_label}: invalid integer for '{field}': {value!r}"
            ) from exc
    else:
        raise ValueError(f"{row_label}: invalid integer for '{field}': {value!r}")
    if parsed < 0:
        raise ValueError(f"{row_label}: '{field}' must be non-negative, got {parsed}")
    return parsed


def _parse_optional_int(value: Any, field: str, row_label: str) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _parse_int(value, field, row_label)


def _parse_optional_float(value: Any, field: str, row_label: str) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{row_label}: invalid number for '{field}': {value!r}")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{row_label}: invalid number for '{field}': {value!r}"
        ) from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise ValueError(
            f"{row_label}: '{field}' must be a non-negative finite number, got {value!r}"
        )
    return parsed


def _parse_dynamic_targets(value: Any, row_label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        parts = _TARGET_SPLIT_RE.split(value)
    elif isinstance(value, (list, tuple)):
        parts = [str(item) for item in value if item is not None]
    else:
        raise ValueError(
            f"{row_label}: 'dynamic_targets' must be a string or list, got {type(value).__name__}"
        )
    return tuple(sorted({p.strip().upper() for p in parts if p.strip()}))


def _normalize_mapping(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {str(k).strip().lower(): v for k, v in raw.items() if k is not None}


def _parse_record(raw: Mapping[str, Any], index: int) -> RuntimeStatRow:
    row_label = f"row {index}"
    record = _normalize_mapping(raw)

    raw_name = _first_value(record, _NAME_KEYS)
    if raw_name is None:
        raise ValueError(f"{row_label}: missing required 'name' value")
    name = str(raw_name).strip().upper()
    if not name:
        raise ValueError(f"{row_label}: missing required 'name' value")

    raw_kind = record.get("kind")
    kind = (
        str(raw_kind).strip().lower()
        if raw_kind is not None and str(raw_kind).strip()
        else "program"
    )
    if kind not in ALLOWED_KINDS:
        allowed = ", ".join(sorted(ALLOWED_KINDS))
        raise ValueError(
            f"{row_label}: invalid kind {kind!r} (expected one of: {allowed})"
        )

    raw_exec = _first_value(record, _EXEC_KEYS)
    if raw_exec is None:
        raise ValueError(f"{row_label}: missing required 'executions' value")
    executions = _parse_int(raw_exec, "executions", row_label)

    avg_ms = _parse_optional_float(record.get("avg_ms"), "avg_ms", row_label)
    cpu_ms = _parse_optional_float(record.get("cpu_ms"), "cpu_ms", row_label)
    period_days = _parse_optional_int(
        record.get("period_days"), "period_days", row_label
    )
    raw_last = record.get("last_run")
    last_run = "" if raw_last is None else str(raw_last).strip()
    raw_source = record.get("source")
    source = "" if raw_source is None else str(raw_source).strip()
    dynamic_targets = _parse_dynamic_targets(record.get("dynamic_targets"), row_label)

    return RuntimeStatRow(
        name=name,
        kind=kind,
        executions=executions,
        avg_ms=avg_ms,
        cpu_ms=cpu_ms,
        last_run=last_run,
        period_days=period_days,
        dynamic_targets=dynamic_targets,
        source=source,
    )


def _weighted_avg_ms(group: list[RuntimeStatRow]) -> float | None:
    with_avg = [r for r in group if r.avg_ms is not None]
    if not with_avg:
        return None
    total_weight = sum(r.executions for r in with_avg)
    if total_weight > 0:
        weighted_sum = sum(
            r.avg_ms * r.executions for r in with_avg if r.avg_ms is not None
        )
        return weighted_sum / total_weight
    return sum(r.avg_ms for r in with_avg if r.avg_ms is not None) / len(with_avg)


def _merge_group(group: list[RuntimeStatRow]) -> RuntimeStatRow:
    if len(group) == 1:
        return group[0]
    first = group[0]
    executions = sum(r.executions for r in group)
    avg_ms = _weighted_avg_ms(group)
    cpu_vals = [r.cpu_ms for r in group if r.cpu_ms is not None]
    cpu_ms = sum(cpu_vals) if cpu_vals else None
    last_run = max((r.last_run for r in group if r.last_run), default="")
    period_vals = [r.period_days for r in group if r.period_days is not None]
    period_days = max(period_vals) if period_vals else None
    targets = tuple(sorted({t for r in group for t in r.dynamic_targets}))
    sources = sorted({r.source for r in group if r.source})
    return RuntimeStatRow(
        name=first.name,
        kind=first.kind,
        executions=executions,
        avg_ms=avg_ms,
        cpu_ms=cpu_ms,
        last_run=last_run,
        period_days=period_days,
        dynamic_targets=targets,
        source=",".join(sources),
    )


def _aggregate_rows(rows: Sequence[RuntimeStatRow]) -> list[RuntimeStatRow]:
    buckets: dict[tuple[str, str], list[RuntimeStatRow]] = {}
    for row in rows:
        buckets.setdefault((row.name, row.kind), []).append(row)
    return [_merge_group(buckets[key]) for key in sorted(buckets)]


def _load_csv_records(text: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise ValueError("runtime stats CSV has no header row")
    headers = {name.strip().lower() for name in reader.fieldnames if name}
    if not (headers & set(_NAME_KEYS)):
        raise ValueError(
            "runtime stats CSV missing required name column"
            " (expected one of: name, program, tran, job)"
        )
    if not (headers & set(_EXEC_KEYS)):
        raise ValueError(
            "runtime stats CSV missing required executions column"
            " (expected one of: executions, count, runs)"
        )
    records: list[dict[str, Any]] = []
    for raw in reader:
        if all(
            v is None or (isinstance(v, str) and not v.strip()) for v in raw.values()
        ):
            continue
        records.append(dict(raw))
    return records


def _load_json_records(text: str) -> list[Mapping[str, Any]]:
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"malformed runtime stats JSON: {exc}") from exc
    if isinstance(payload, list):
        items: Any = payload
    elif isinstance(payload, dict):
        if "records" in payload:
            items = payload["records"]
        elif "stats" in payload:
            items = payload["stats"]
        else:
            raise ValueError(
                "runtime stats JSON object must contain a 'records' or 'stats' list"
            )
    else:
        raise ValueError(
            "runtime stats JSON must be a list or an object with 'records'/'stats'"
        )
    if not isinstance(items, list):
        raise ValueError("runtime stats JSON records must be a list")
    out: list[Mapping[str, Any]] = []
    for idx, item in enumerate(items, 1):
        if not isinstance(item, Mapping):
            raise ValueError(
                f"row {idx}: expected JSON object, got {type(item).__name__}"
            )
        out.append(item)
    return out


def load_runtime_stats_file(path: Path | str) -> list[RuntimeStatRow]:
    """Load, validate, normalize, and aggregate a CSV or JSON runtime stats file."""
    target = Path(path)
    suffix = target.suffix.lower()
    if suffix not in (".csv", ".json"):
        raise ValueError(
            f"unsupported runtime stats file format {target.suffix!r}"
            " (expected .csv or .json)"
        )
    try:
        text = target.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot read runtime stats file {target}: {exc}") from exc
    raw_records: Sequence[Mapping[str, Any]] = (
        _load_csv_records(text) if suffix == ".csv" else _load_json_records(text)
    )
    parsed = [_parse_record(rec, idx) for idx, rec in enumerate(raw_records, 1)]
    return _aggregate_rows(parsed)


def write_runtime_stats(con: DbConnection, rows: Sequence[RuntimeStatRow]) -> int:
    """Replace all rows in ``runtime_stats`` with *rows* (aggregated by primary key).

    Works on both SQLite and PostgreSQL via :class:`DbConnection`.
    """
    aggregated = _aggregate_rows(rows)
    con.execute("DELETE FROM runtime_stats")
    if not aggregated:
        return 0
    payload = [
        (
            r.name,
            r.kind,
            r.executions,
            r.avg_ms,
            r.cpu_ms,
            r.last_run,
            r.period_days,
            json.dumps(list(r.dynamic_targets)),
            r.source,
        )
        for r in aggregated
    ]
    con.executemany(
        f"INSERT INTO runtime_stats ({RUNTIME_STATS_COLUMNS})"  # noqa: S608
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        payload,
    )
    return len(aggregated)


def _decode_targets(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        logger.debug("malformed dynamic_targets JSON in runtime_stats: %r", raw)
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def read_runtime_stats(con: DbConnection) -> list[dict[str, Any]]:
    """Read all rows from ``runtime_stats``, ordered by executions descending.

    Returns ``[]`` when the database predates schema version 13 (no table).
    Works on both SQLite and PostgreSQL via :class:`DbConnection`.
    """
    if not has_table(con, "runtime_stats"):
        return []
    rows = con.execute(
        f"SELECT {RUNTIME_STATS_COLUMNS} FROM runtime_stats"  # noqa: S608
        " ORDER BY executions DESC, name ASC, kind ASC"
    ).fetchall()
    return [
        {
            "name": str(name),
            "kind": str(kind),
            "executions": int(executions),
            "avg_ms": float(avg_ms) if avg_ms is not None else None,
            "cpu_ms": float(cpu_ms) if cpu_ms is not None else None,
            "last_run": str(last_run or ""),
            "period_days": int(period_days) if period_days is not None else None,
            "dynamic_targets": _decode_targets(dynamic_targets),
            "source": str(source or ""),
        }
        for (
            name,
            kind,
            executions,
            avg_ms,
            cpu_ms,
            last_run,
            period_days,
            dynamic_targets,
            source,
        ) in rows
    ]
