"""The run document as JSON and as a markdown comparison someone reads."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .score import arm_aggregates

ANSWER_PREVIEW = 1200


def write_json(document: dict[str, Any], path: Path) -> None:
    path.write_text(
        json.dumps(document, indent=2, default=str) + "\n", encoding="utf-8"
    )


def _fmt(number: float | int | None, digits: int = 0) -> str:
    if number is None:
        return "-"
    return f"{number:,.{digits}f}"


def to_markdown(document: dict[str, Any]) -> str:
    """The comparison: one aggregate row per arm, a per-task grid, answers."""
    engine = document["engine"]
    model = document.get("model") or "-"
    lines = [
        f"# aibench: {document['corpus']} (engine {engine}, model {model})",
        "",
        "## Aggregate",
        "",
        "| arm | tasks | correct | partial | wrong | error | recall | "
        "forbidden | citations ok | tokens in | tokens out | cost $ | wall s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    rows = arm_aggregates(document)
    for arm in sorted(rows):
        row = rows[arm]
        lines.append(
            f"| {arm} | {row['tasks']} | {row['correct']} | {row['partial']} "
            f"| {row['wrong']} | {row['errors']} | {row['recall']} "
            f"| {row['forbidden']} | {row['citations_ok']}/{row['tasks']} "
            f"| {_fmt(row['tokens_in'])} | {_fmt(row['tokens_out'])} "
            f"| {_fmt(row['cost_usd'], 4)} | {_fmt(row['wall_seconds'], 3)} |"
        )
    if "raw" in rows and "lucille" in rows:
        raw, equipped = rows["raw"], rows["lucille"]
        lines.append("")
        lines.append("### raw / lucille (below 1 favours lucille)")
        lines.append("")
        lines.append(f"- tokens in: {_ratio(raw['tokens_in'], equipped['tokens_in'])}")
        lines.append(
            f"- tokens out: {_ratio(raw['tokens_out'], equipped['tokens_out'])}"
        )
        lines.append(f"- cost: {_ratio(raw['cost_usd'], equipped['cost_usd'])}")
        lines.append(f"- recall: raw {raw['recall']} vs lucille {equipped['recall']}")
        lines.append(
            f"- forbidden claims: raw {raw['forbidden']} vs lucille "
            f"{equipped['forbidden']}"
        )
    lines += [
        "",
        "## Tasks",
        "",
        "| id | cat | arm | verdict | recall | "
        "forbidden | tokens in | tokens out | calls | wall s |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for score in document["scores"]:
        lines.append(
            f"| {score['task_id']} | {score['category']} | {score['arm']} "
            f"| {score['verdict']} | {score['recall']:.2f} "
            f"| {len(score['forbidden'])} | {score['tokens_in']:,} "
            f"| {score['tokens_out']:,} | {len(score['steps'])} "
            f"| {score['wall_seconds']:.3f} |"
        )
    lines += ["", "## Answers", ""]
    for score in document["scores"]:
        lines.append(f"### {score['task_id']} - {score['arm']} ({score['verdict']})")
        lines.append("")
        answer = score["answer"] or "(no answer)"
        if len(answer) > ANSWER_PREVIEW:
            answer = answer[:ANSWER_PREVIEW] + " ..."
        lines.append(answer)
        if score["error"]:
            lines.append("")
            lines.append(f"error: {score['error']}")
        lines.append("")
    return "\n".join(lines)


def _ratio(raw: float, equipped: float) -> str:
    if not equipped:
        return "-"
    return f"{raw / equipped:.2f}"
