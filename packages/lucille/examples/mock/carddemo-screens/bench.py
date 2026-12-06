"""Run each scenario with `lu mock screens --json` and print one line per
scenario (turns, checks, time) and which online programs ran.

    python3 bench.py WORK_DIR CBL_DIR SCENARIO...
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path


def online_programs(cbl: Path) -> set[str]:
    """Every program that issues an EXEC CICS command."""
    return {
        path.stem.upper()
        for path in cbl.glob("*.cbl")
        if "EXEC CICS" in path.read_text(encoding="latin-1").upper()
    }


def run(work: Path, scenario: str) -> tuple[dict, float]:
    name = Path(scenario).name
    started = time.perf_counter()
    done = subprocess.run(
        ["lu", "mock", "screens", name, "--json"],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    seconds = time.perf_counter() - started
    (work / "reports" / f"{Path(name).stem}.json").write_text(done.stdout)
    try:
        return json.loads(done.stdout), seconds
    except json.JSONDecodeError:
        sys.stderr.write(done.stdout + done.stderr)
        return {"name": name, "passed": False, "turns": [], "problems": []}, seconds


def main() -> int:
    work, cbl, scenarios = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
    ran: set[str] = set()
    failed = 0
    total_seconds = 0.0
    print(f"{'scenario':<36} {'turns':>5} {'checks':>6} {'passed':>6} {'seconds':>7}")
    for scenario in scenarios:
        report, seconds = run(work, scenario)
        total_seconds += seconds
        turns = report.get("turns", [])
        checks = [c for t in turns for c in t.get("checks", [])]
        good = sum(1 for c in checks if c.get("passed"))
        for turn in turns:
            ran.update(p.upper() for p in turn.get("programs", []))
        failed += 0 if report.get("passed") else 1
        mark = "" if report.get("passed") else "  FAILED"
        print(
            f"{report.get('name', scenario)[:36]:<36} {len(turns):>5} "
            f"{len(checks):>6} {good:>6} {seconds:>7.1f}{mark}"
        )
        for problem in report.get("problems", []):
            print(f"    problem: {problem}")
    online = online_programs(cbl)
    print(f"{'all':<36} {'':>5} {'':>6} {'':>6} {total_seconds:>7.1f}")
    print(f"\nonline programs run: {len(ran & online)} of {len(online)}")
    print("  ran:     " + " ".join(sorted(ran & online)))
    print("  not run: " + " ".join(sorted(online - ran)))
    print(f"reports: {work / 'reports'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
