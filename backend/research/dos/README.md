# Load tests: DoS / DDoS before and after hardening

Measures how a **legitimate user** (the canary) fares while the stack is flooded. Everything runs in
containers on the stack's compose network; only the local stack is ever targeted.

## Files

| Path | What |
|---|---|
| `run.py` | Host-side runner (needs the docker CLI, standard library only): `build`, `seed`, `run` |
| `analyze.py` | Summaries in `results/dos/summary/` (per run, per scenario, ramp, failover timeline) |
| `k6/canary.js` | Legitimate user: list files + download one file, 2 iterations/s |
| `k6/flood.js` | HTTP flood (authenticated `GET /api/files`) from one container = one IP |
| `k6/brute.js` | Login brute force, 20 req/s |
| `k6/ramp.js` | Rising flood plateaus to find the attack rate R1 |
| `k6/seed.js` | Gives the canary account one small file |
| `slowhttptest/Dockerfile` | Slowloris tool (Debian package) |

k6 is pinned by digest in `run.py` (`grafana/k6:2.4.0`).

## Scenarios

| id | attack |
|---|---|
| S0 | none |
| S1 | one container floods at R1 req/s |
| S2 | `--sources` containers (default 20), R1 / sources each |
| S3 | Slowloris: 1,000 slow-header connections |
| S4 | login brute force (control: already rate-limited in the app) |
| S5 | 0.2 × R1 flood, then `kill -9` (or `--s5-mode stop`) of `--kill-service` |
| RAMP | flood plateaus `--ramp-rates`, `--ramp-step` s each |

Each run: restart `--restart` services, clear the rate-limit keys in Redis, canary starts, 10 s warm-up,
attack (default 60 s), 10 s cool-down. Output: `results/dos/<state>/<scenario>/r<n>/` with the k6 CSVs,
`docker stats` samples and `manifest.json` (commits, image digests, times of the attack window and kill).

## Usage

```bash
# stack running (docker compose up -d)
python backend/research/dos/run.py build      # slowhttptest image
python backend/research/dos/run.py seed       # two test accounts + the canary's file
python backend/research/dos/run.py run --state before --scenario RAMP
python backend/research/dos/analyze.py        # prints the suggested R1
python backend/research/dos/run.py run --state before --scenario S0 S1 S2 S3 S4 --rate <R1>
# after hardening: through the keepalived VIP, both nginx restarted per run, lb-1 retakes the VIP
A="--target https://172.29.50.200:8443 --restart nginx nginx-2 backend --settle 6 --rate <R1>"
python backend/research/dos/run.py run --state after --scenario S0 S1 S2 S3 S4 S5 $A
python backend/research/dos/run.py run --state after-stop --scenario S5 --s5-mode stop $A
```

`--project-dir` points the runner at another checkout (e.g. a worktree of the old state); the scripts
themselves do not depend on the app version.

Limits: attacker and server share one machine and one Docker VM; no network-level (L3/L4) floods.
