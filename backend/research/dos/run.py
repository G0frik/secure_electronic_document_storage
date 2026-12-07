"""Load-test runner: drives k6 / slowhttptest containers against a running compose stack.

Runs on the host (needs the docker CLI), standard library only. One run = reset the
stack, start the canary, wait WARM s, run the attack, wait for the canary to finish.
Each run writes k6 CSVs, docker stats and manifest.json to
results/dos/<state>/<scenario>/r<n>/.

    python backend/research/dos/run.py seed
    python backend/research/dos/run.py run --state before --scenario RAMP
    python backend/research/dos/run.py run --state before --scenario S1 --rate 200 --repeats 3
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "results" / "dos"
K6_IMAGE = (
    "grafana/k6:2.4.0@sha256:d41bb79cd8de5a7ad619b53570e3712633e8bff0937010a5c6c57a4747e7a276"
)
SLOW_IMAGE = "load-tests-slowhttptest"
WARM, ATTACK, COOL = 10, 60, 10
# Local test accounts without TOTP, created by `seed` (the demo users may have TOTP on).
CANARY = ("loadtest-canary@example.com", "LoadTestCanary-Password-1")
ATTACKER = ("loadtest-attacker@example.com", "LoadTestAttacker-Password-1")
CREATE_USERS = """
from app.wsgi import app
from app.services import users
with app.app_context():
    for email, password in {accounts!r}:
        if users.get_user_by_email(email) is None:
            users.create_user(email=email, password=password)
            print("created", email)
"""
SCENARIOS = ("S0", "S1", "S2", "S3", "S4", "S5", "RAMP")


def sh(*cmd: str, check: bool = True, capture: bool = True) -> str:
    r = subprocess.run(cmd, check=check, capture_output=capture, text=True)  # noqa: S603
    return r.stdout.strip() if capture else ""


def compose(a: argparse.Namespace, *cmd: str, **kw) -> str:  # type: ignore[no-untyped-def]
    return sh("docker", "compose", "--project-directory", str(a.project_dir), *cmd, **kw)


def network_of(a: argparse.Namespace) -> str:
    cid = compose(a, "ps", "-q", "backend")
    if not cid:
        raise SystemExit("backend is not running: start the stack first")
    nets = sh(
        "docker",
        "inspect",
        cid,
        "--format",
        "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}",
    )
    return nets.split()[0]


def k6(
    a: argparse.Namespace, name: str, script: str, out: Path, env: dict[str, object], detach: bool
) -> str:
    """Start one k6 container; returns its id (detached) or waits for it."""
    cmd = ["docker", "run", "--rm", "--name", name, "--network", a.network,
           "-v", f"{HERE / 'k6'}:/scripts:ro", "-v", f"{out}:/out",
           "-e", f"TARGET={a.target}"]  # fmt: skip
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += ["-d"] if detach else []
    tag = name.removeprefix("dos-")
    cmd += [K6_IMAGE, "run", "--no-usage-report", "--quiet",
            "--out", f"csv=/out/{tag}.csv", "--summary-export", f"/out/{tag}_summary.json",
            f"/scripts/{script}"]  # fmt: skip
    # An attacker that exits non-zero (e.g. its login timed out) must not stop the series.
    return sh(*cmd, check=detach)


def wait_healthy(a: argparse.Namespace, timeout: float = 180) -> None:
    probe = ("import http from 'k6/http'; import exec from 'k6/execution';"
             "export const options = {insecureSkipTLSVerify: true};"
             "export default function () { if (http.get(`${__ENV.TARGET}/healthz`, {timeout: '3s'}).status !== 200)"
             " exec.test.abort('not ready'); }")  # fmt: skip
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = subprocess.run(["docker", "run", "--rm", "-i", "--network", a.network, "-e", f"TARGET={a.target}",  # noqa: S603, S607
                            K6_IMAGE, "run", "--no-usage-report", "--quiet", "-"],
                           input=probe, capture_output=True, text=True)  # fmt: skip
        if r.returncode == 0:
            return
        time.sleep(2)
    raise SystemExit(f"{a.target}/healthz not ready after {timeout:.0f} s")


def reset(a: argparse.Namespace) -> None:
    """Fresh nginx/backend processes and empty rate-limit counters (sessions stay)."""
    compose(a, "restart", *a.restart)
    # with the app's own settings: works whatever TLS the stack's Redis asks for
    compose(a, "exec", "-T", "backend", "python", "-c",
            "import redis; from app.config import settings; r = redis.from_url(settings.redis_url);"
            " [r.delete(k) for k in r.scan_iter('LIMITER*')]")  # fmt: skip
    wait_healthy(a)
    time.sleep(a.settle)  # e.g. let the preferred keepalived node take the VIP back


class Stats(threading.Thread):
    """`docker stats` of the stack's containers, one JSON line per container per sample."""

    def __init__(self, a: argparse.Namespace, path: Path) -> None:
        super().__init__(daemon=True)
        self.ids = compose(a, "ps", "-q").split()
        self.path, self.stop_flag = path, threading.Event()

    def run(self) -> None:
        with self.path.open("w") as f:
            while not self.stop_flag.is_set():
                ts = time.time()
                lines = sh(
                    "docker",
                    "stats",
                    "--no-stream",
                    "--format",
                    "{{json .}}",
                    *self.ids,
                    check=False,
                )
                for line in lines.splitlines():
                    f.write(json.dumps({"ts": ts, **json.loads(line)}) + "\n")
                f.flush()


def attack(a: argparse.Namespace, scenario: str, out: Path, m: dict) -> None:  # type: ignore[type-arg]
    dur = f"{a.attack_seconds}s"
    bob = {"EMAIL": ATTACKER[0], "PASSWORD": ATTACKER[1]}
    if scenario == "S0":
        time.sleep(a.attack_seconds)
    elif scenario == "S1":
        k6(a, "dos-flood", "flood.js", out, {**bob, "RATE": a.rate, "DURATION": dur}, detach=False)
    elif scenario == "S2":
        per = max(1, round(a.rate / a.sources))
        m["rate_per_source"] = per
        ids = [k6(a, f"dos-flood{i:02d}", "flood.js", out, {**bob, "RATE": per, "DURATION": dur}, detach=True)
               for i in range(a.sources)]  # fmt: skip
        # not `docker wait a b c`: it waits one by one, and --rm removes the others meanwhile
        while set(ids) & set(sh("docker", "ps", "-q", "--no-trunc").split()):
            time.sleep(1)
    elif scenario == "S3":
        sh("docker", "run", "--rm", "--name", "dos-slowloris", "--network", a.network, "-v", f"{out}:/out",
           SLOW_IMAGE, "-H", "-c", "1000", "-r", "200", "-i", "10", "-x", "24", "-p", "3",
           "-l", str(a.attack_seconds), "-u", f"{a.target}/", "-g", "-o", "/out/slowloris")  # fmt: skip
    elif scenario == "S4":
        k6(
            a,
            "dos-brute",
            "brute.js",
            out,
            {"EMAIL": CANARY[0], "RATE": 20, "DURATION": dur},
            detach=False,
        )
    elif scenario == "S5":
        cid = k6(a, "dos-flood", "flood.js", out, {**bob, "RATE": max(1, round(a.rate * 0.2)), "DURATION": dur},
                 detach=True)  # fmt: skip
        time.sleep(a.attack_seconds / 3)
        victim = compose(a, "ps", "-q", a.kill_service)
        m["kill"] = {"service": a.kill_service, "mode": a.s5_mode, "ts": time.time()}
        sh("docker", "kill", "-s", "KILL", victim) if a.s5_mode == "kill" else sh(
            "docker", "stop", victim
        )
        sh("docker", "wait", cid)
        compose(a, "start", a.kill_service)
    elif scenario == "RAMP":
        rates = a.ramp_rates.split(",")
        m["ramp"] = {"rates": rates, "step_seconds": a.ramp_step}
        k6(a, "dos-ramp", "ramp.js", out, {**bob, "RATES": a.ramp_rates, "STEP_SECONDS": a.ramp_step},
           detach=False)  # fmt: skip


def attack_seconds(a: argparse.Namespace, scenario: str) -> int:
    return len(a.ramp_rates.split(",")) * a.ramp_step if scenario == "RAMP" else a.attack_seconds


def manifest_base(a: argparse.Namespace) -> dict:  # type: ignore[type-arg]
    return {
        "state": a.state,
        "target": a.target,
        "project_commit": sh("git", "-C", str(a.project_dir), "rev-parse", "HEAD"),
        "scripts_commit": sh("git", "-C", str(HERE), "rev-parse", "HEAD"),
        "scripts_dirty": bool(sh("git", "-C", str(HERE), "status", "--porcelain", "--", ".")),
        "images": json.loads(compose(a, "images", "--format", "json") or "[]"),
        "k6_image": K6_IMAGE,
        "slowhttptest_image": sh(
            "docker", "image", "inspect", SLOW_IMAGE, "--format", "{{.Id}}", check=False
        ),
        "docker": sh("docker", "version", "--format", "{{.Server.Version}}"),
        "host": {"cpu": platform.processor(), "cores": os.cpu_count(), "os": platform.platform()},
        "phases_s": {"warm": WARM, "attack": a.attack_seconds, "cool": COOL},
    }


def run_once(a: argparse.Namespace, scenario: str, rep: int) -> None:
    out = RESULTS / a.state / scenario / f"r{rep}"
    if out.exists() and any(out.iterdir()) and not a.overwrite:
        print(f"skip {out} (exists)")
        return
    out.mkdir(parents=True, exist_ok=True)
    m = {
        **manifest_base(a),
        "scenario": scenario,
        "repeat": rep,
        "rate": a.rate,
        "sources": a.sources,
    }
    print(f"[{datetime.now():%H:%M:%S}] {a.state} {scenario} r{rep}: reset")
    reset(a)
    stats = Stats(a, out / "stats.jsonl")
    stats.start()
    canary_s = WARM + attack_seconds(a, scenario) + COOL + 20  # slack for k6 start/stop
    cid = k6(a, "dos-canary", "canary.js", out,
             {"EMAIL": CANARY[0], "PASSWORD": CANARY[1], "DURATION": f"{canary_s}s"}, detach=True)  # fmt: skip
    m["start"] = time.time()
    time.sleep(WARM)
    m["attack_start"] = time.time()
    attack(a, scenario, out, m)
    m["attack_end"] = time.time()
    sh("docker", "wait", cid)
    m["end"] = time.time()
    stats.stop_flag.set()
    stats.join()
    (out / "manifest.json").write_text(json.dumps(m, indent=2, default=str))
    print(f"[{datetime.now():%H:%M:%S}] done -> {out}")


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("command", choices=["seed", "run", "build"])
    p.add_argument(
        "--project-dir",
        type=Path,
        default=HERE.parents[2],
        help="compose project (a worktree for 'before')",
    )
    p.add_argument(
        "--target",
        default="https://nginx:8443",
        help="TLS entry on the compose network (after: the VIP)",
    )
    p.add_argument("--state", choices=["before", "after", "after-stop", "edge-tls", "smoke"], default="smoke")
    p.add_argument("--scenario", choices=SCENARIOS, nargs="+", default=["S0"])
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument(
        "--rate", type=int, default=0, help="R1: total attack rate (req/s) for S1, S2, S5"
    )
    p.add_argument("--sources", type=int, default=20, help="attacker containers in S2")
    p.add_argument("--attack-seconds", type=int, default=ATTACK)
    p.add_argument(
        "--restart",
        nargs="+",
        default=["nginx", "backend"],
        help="services restarted before each run",
    )
    p.add_argument("--kill-service", default="nginx", help="S5: the MASTER nginx")
    p.add_argument("--s5-mode", choices=["kill", "stop"], default="kill")
    p.add_argument("--ramp-rates", default="25,50,100,200,400,800")
    p.add_argument("--ramp-step", type=int, default=20)
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--settle", type=float, default=0, help="seconds to wait after the reset")
    a = p.parse_args()

    if a.command == "build":
        sh("docker", "build", "-t", SLOW_IMAGE, str(HERE / "slowhttptest"), capture=False)
        return
    a.network = network_of(a)
    if a.command == "seed":
        script = CREATE_USERS.format(accounts=[CANARY, ATTACKER])
        compose(a, "exec", "-T", "backend", "python", "-c", script, capture=False)
        sh("docker", "run", "--rm", "--network", a.network, "-v", f"{HERE / 'k6'}:/scripts:ro",
           "-e", f"TARGET={a.target}", "-e", f"EMAIL={CANARY[0]}", "-e", f"PASSWORD={CANARY[1]}",
           K6_IMAGE, "run", "--no-usage-report", "--quiet", "/scripts/seed.js", capture=False)  # fmt: skip
        return
    if any(s in ("S1", "S2", "S5") for s in a.scenario) and a.rate <= 0:
        raise SystemExit("--rate is required for S1, S2 and S5 (from the RAMP run)")
    for scenario in a.scenario:
        for rep in range(1, (1 if scenario == "RAMP" else a.repeats) + 1):
            run_once(a, scenario, rep)
    print(f"finished at {datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}")


if __name__ == "__main__":
    main()
