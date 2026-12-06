"""Load-test analysis: k6 CSV parsing, canary window metrics, R1 rule."""

from __future__ import annotations

import math
from pathlib import Path

from research.dos import analyze as an

HEADER = "metric_name,timestamp,metric_value,check,error,error_code,expected_response,group,method,name,proto,scenario,service,status,subproto,tls_version,url,extra_tags,metadata\n"  # noqa: E501


def _row(
    ts: str, ms: float, status: int, metric: str = "http_req_duration", scenario: str = "canary"
) -> str:
    return f"{metric},{ts},{ms},,,,,,GET,list,HTTP/1.1,{scenario},,{status},,,u,,\n"


def test_requests_keeps_only_durations_and_parses_timestamps(tmp_path: Path) -> None:
    p = tmp_path / "canary.csv"
    p.write_text(HEADER + _row("1765000000", 12.5, 200) + _row("1765000001", 1, 200, metric="http_reqs")
                 + _row("1765000001500", 30, 0) + _row("2025-12-06T05:46:42Z", 5, 429))  # fmt: skip
    reqs = an.requests(p)
    assert [(r["ts"], r["status"]) for r in reqs] == [
        (1765000000, 200),
        (1765000001.5, 0),
        (1765000002, 429),
    ]


def test_canary_metrics_window_success_and_timeouts() -> None:
    reqs = [{"ts": t, "ms": 10.0, "status": 200} for t in range(10)]
    reqs += [{"ts": 5.5, "ms": 0.0, "status": 0}, {"ts": 20, "ms": 10.0, "status": 500}]
    m = an.canary_metrics(reqs, 5, 10)  # 5 ok + 1 without response; ts 20 is outside
    assert m["canary_n"] == 6
    assert math.isclose(m["canary_success"], 5 / 6)
    assert m["canary_no_response"] == 1
    assert m["canary_p99_ms"] == 5000  # a missing response counts at the timeout
    assert m["canary_p50_ms"] == 10


def test_attacker_shares() -> None:
    reqs = [{"status": s} for s in (200, 429, 429, 0)]
    m = an.attacker_metrics(reqs, 2)
    assert (m["attack_rate"], m["attack_429"], m["attack_no_response"]) == (2, 0.5, 0.25)


def test_suggest_r1_is_twice_the_last_healthy_plateau() -> None:
    rows = [
        {"stage_rate": 50, "canary_p95_ms": 80, "canary_success": 1.0},
        {"stage_rate": 100, "canary_p95_ms": 900, "canary_success": 1.0},
        {"stage_rate": 200, "canary_p95_ms": 2500, "canary_success": 1.0},
        {"stage_rate": 400, "canary_p95_ms": 5000, "canary_success": 0.4},
    ]
    assert an.suggest_r1(rows) == 200
    assert an.suggest_r1(rows[2:]) is None
