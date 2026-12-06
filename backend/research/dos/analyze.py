"""Summarise load-test runs from results/dos/<state>/<scenario>/r<n>/.

Standard library only (runs on the host or in the worker). Writes results/dos/summary/:
- runs.csv: one row per run (canary during the attack window, attacker status mix, backend CPU);
- table.csv / table.md: per (state, scenario) the median over repeats, with min–max;
- ramp.csv: canary and attacker per ramp plateau, plus the suggested R1;
- failover.csv: canary success per 1 s bin around the S5 kill.

    python backend/research/dos/analyze.py
"""

from __future__ import annotations

import csv
import json
import math
import statistics
import sys
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

RESULTS = Path(__file__).resolve().parent.parent / "results" / "dos"
SLOW_MS = 2000.0  # canary p95 above this = degraded (ramp rule)


def parse_ts(v: str) -> float:
    """k6 CSV timestamps: unix seconds, unix ms/µs, or RFC 3339."""
    try:
        x = float(v)
    except ValueError:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    while x > 1e11:  # ms or µs
        x /= 1000
    return x


def requests(path: Path) -> list[dict]:  # type: ignore[type-arg]
    """One dict per HTTP request: ts, ms, status (0 = no response), scenario.

    Requests made in setup() (login) have no scenario and are dropped.
    """
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return [
            {"ts": parse_ts(r["timestamp"]), "ms": float(r["metric_value"]),
             "status": int(float(r["status"] or 0)), "scenario": r["scenario"]}
            for r in csv.DictReader(f)
            if r["metric_name"] == "http_req_duration" and r.get("scenario")
        ]  # fmt: skip


def pct(values: list[float], q: float) -> float:
    """Nearest-rank percentile; NaN for an empty list."""
    if not values:
        return math.nan
    s = sorted(values)
    return s[max(0, math.ceil(q / 100 * len(s)) - 1)]


def canary_metrics(reqs: Iterable[dict], t0: float, t1: float, timeout_ms: float = 5000) -> dict:  # type: ignore[type-arg]
    """Canary in [t0, t1): a request succeeds with a 2xx; a missing response counts at the timeout."""
    w = [r for r in reqs if t0 <= r["ts"] < t1]
    ok = [r for r in w if 200 <= r["status"] < 300]
    ms = [r["ms"] if r["status"] else timeout_ms for r in w]
    return {
        "canary_n": len(w),
        "canary_success": len(ok) / len(w) if w else math.nan,
        "canary_p50_ms": pct(ms, 50),
        "canary_p95_ms": pct(ms, 95),
        "canary_p99_ms": pct(ms, 99),
        "canary_no_response": sum(1 for r in w if r["status"] == 0),
    }


def attacker_metrics(reqs: list[dict], seconds: float) -> dict:  # type: ignore[type-arg]
    n = len(reqs)

    def share(pred) -> float:  # type: ignore[no-untyped-def]
        return sum(1 for r in reqs if pred(r["status"])) / n if n else math.nan

    return {
        "attack_n": n,
        "attack_rate": n / seconds if seconds else math.nan,
        "attack_2xx": share(lambda s: 200 <= s < 300),
        "attack_429": share(lambda s: s == 429),
        "attack_5xx": share(lambda s: s >= 500),
        "attack_no_response": share(lambda s: s == 0),
    }


def cpu_percent(stats_path: Path, name_part: str, t0: float, t1: float) -> float:
    vals = []
    if stats_path.exists():
        for line in stats_path.read_text(encoding="utf-8").splitlines():
            s = json.loads(line)
            if name_part in s.get("Name", "") and t0 <= s["ts"] < t1:
                vals.append(float(s["CPUPerc"].rstrip("%")))
    return statistics.median(vals) if vals else math.nan


def slowloris(run: Path) -> dict:  # type: ignore[type-arg]
    """slowhttptest CSV: max connections it held open, share of seconds the probe got through."""
    path = run / "slowloris.csv"
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return {}
    avail = [r for r in rows if r.get("service available", r.get("Service Available", "")).strip()]
    return {
        "slow_max_connected": max(int(r.get("connected", r.get("Connected", 0)) or 0) for r in rows),
        "slow_service_available": (
            sum(1 for r in avail if float(r.get("service available", r.get("Service Available"))) > 0) / len(avail)
            if avail else math.nan
        ),
    }  # fmt: skip


def summarise_run(run: Path) -> dict:  # type: ignore[type-arg]
    m = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    canary = requests(run / "canary.csv")
    attackers = [
        r
        for p in sorted(run.glob("*.csv"))
        if p.stem not in ("canary", "slowloris")
        for r in requests(p)
    ]
    t0, t1 = m["attack_start"], m["attack_end"]
    row = {
        "state": m["state"],
        "scenario": m["scenario"],
        "repeat": m["repeat"],
        "rate": m.get("rate"),
    }
    row |= canary_metrics(canary, t0, t1)
    row |= {
        f"pre_{k}": v
        for k, v in canary_metrics(canary, m["start"], t0).items()
        if k != "canary_no_response"
    }
    row |= attacker_metrics([r for r in attackers if t0 <= r["ts"] < t1], t1 - t0)
    row["backend_cpu_pct"] = cpu_percent(run / "stats.jsonl", "backend", t0, t1)
    row["nginx_cpu_pct"] = cpu_percent(run / "stats.jsonl", "nginx", t0, t1)
    row |= slowloris(run)
    return row


def ramp_table(run: Path) -> list[dict]:  # type: ignore[type-arg]
    canary = requests(run / "canary.csv")
    by_stage: dict[str, list[dict]] = defaultdict(list)  # type: ignore[type-arg]
    for r in requests(run / "ramp.csv"):
        by_stage[r["scenario"]].append(r)
    rows = []
    for stage, reqs in sorted(by_stage.items(), key=lambda kv: int(kv[0].split("_")[1])):
        t0, t1 = min(r["ts"] for r in reqs), max(r["ts"] for r in reqs) + 1
        rows.append({"stage_rate": int(stage.split("_")[1]), **canary_metrics(canary, t0, t1),
                     **attacker_metrics(reqs, t1 - t0)})  # fmt: skip
    return rows


def suggest_r1(rows: list[dict]) -> int | None:  # type: ignore[type-arg]
    """R1 = 2 × the highest plateau the canary still handled (p95 ≤ 2 s, ≥ 99 % success)."""
    ok = [
        r["stage_rate"]
        for r in rows
        if r["canary_p95_ms"] <= SLOW_MS and r["canary_success"] >= 0.99
    ]
    return 2 * max(ok) if ok else None


def failover(run: Path) -> list[dict]:  # type: ignore[type-arg]
    m = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    kill = m["kill"]["ts"]
    bins: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for r in requests(run / "canary.csv"):
        b = bins[math.floor(r["ts"] - kill)]
        b[0] += 1
        b[1] += 200 <= r["status"] < 300
    return [{"run": run.relative_to(RESULTS).as_posix(), "second": s, "requests": n, "ok": ok}
            for s, (n, ok) in sorted(bins.items())]  # fmt: skip


def fmt(values: list[float], pattern: str) -> str:
    v = [x for x in values if not (isinstance(x, float) and math.isnan(x))]
    if not v:
        return "–"
    mid = pattern.format(statistics.median(v))
    return mid if len(v) == 1 else f"{mid} ({pattern.format(min(v))}–{pattern.format(max(v))})"


def write_csv(path: Path, rows: list[dict]) -> None:  # type: ignore[type-arg]
    if not rows:
        return
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    out = RESULTS / "summary"
    out.mkdir(parents=True, exist_ok=True)
    runs = sorted(
        p.parent for p in RESULTS.glob("*/*/r*/manifest.json") if p.parts[-4] != "summary"
    )
    rows = [summarise_run(r) for r in runs if r.parts[-2] != "RAMP"]
    write_csv(out / "runs.csv", rows)

    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)  # type: ignore[type-arg]
    for r in rows:
        groups[(r["state"], r["scenario"])].append(r)
    table = []
    for (state, scenario), g in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        table.append({
            "scenario": scenario, "state": state, "runs": len(g),
            "canary success %": fmt([100 * r["canary_success"] for r in g], "{:.1f}"),
            "canary p95 ms": fmt([r["canary_p95_ms"] for r in g], "{:.0f}"),
            "attack 429 %": fmt([100 * r["attack_429"] for r in g], "{:.1f}"),
            "attack req/s": fmt([r["attack_rate"] for r in g], "{:.0f}"),
            "backend CPU %": fmt([r["backend_cpu_pct"] for r in g], "{:.0f}"),
        })  # fmt: skip
    write_csv(out / "table.csv", table)
    if table:
        head = list(table[0])
        md = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        md += ["| " + " | ".join(str(r[h]) for h in head) + " |" for r in table]
        (out / "table.md").write_text(
            "Median over repeats (min–max), attack window only.\n\n" + "\n".join(md) + "\n",
            encoding="utf-8",
        )
        print("\n".join(md))

    for ramp_run in sorted(RESULTS.glob("*/RAMP/r*")):
        rt = ramp_table(ramp_run)
        write_csv(out / f"ramp_{ramp_run.parts[-3]}.csv", rt)
        print(f"ramp {ramp_run.parts[-3]}: suggested R1 = {suggest_r1(rt)} req/s")
    fo = [b for r in runs if r.parts[-2] == "S5" for b in failover(r)]
    write_csv(out / "failover.csv", fo)


if __name__ == "__main__":
    main()
