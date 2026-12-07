"""Host side of the admin playground: llama-server in router mode + the GPU NLI server (stdlib only).

    python backend/research/playground_host.py start | stop | status

start: writes the router presets (one section per research model label, same server args as the
research runs: -c 8192, -ngl 999, -np 1, plus the per-model extras), starts llama-server on :18080
(--models-max 1: one LLM in VRAM at a time; models load on first request) and nli_server.py on :18081
in the host .venv, then waits until both answer. stop: kills both. The playground worker frees the GPU
between NLI and LLM rows through their unload endpoints.

Both servers speak HTTPS only to 127.0.0.1 and need a bearer key. start() reads the key from Vault and
has Vault's PKI issue a fresh server certificate (30 days) for host.docker.internal; the private key
and key file are deleted once both servers are up, so the secrets live only in Vault and in the
running processes. Vault is reached through nginx (https://localhost:8200) with the launcher's own
token (HOST_MODELS_VAULT_TOKEN from the environment or .env; vault-init creates it).

Known limit (llama.cpp b12317 router mode): the router starts each loaded model as a child server on
a random 127.0.0.1 port with plain HTTP and no API key, and has no option to pass either to it. While
a model is loaded, local processes and containers can call that port directly. The service's LLM
mode does not need the router: a single-model llama-server takes TLS and the key itself (README).
"""

# Local operator tool: starts local processes (llama-server, the NLI server).
# ruff: noqa: S603, S607, S310

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
LLAMA = Path.home() / "llm/llama.cpp/b12317/llama-server.exe"
MODELS = Path.home() / "llm/models"
VENV_PY = REPO / ".venv/Scripts/python.exe"
STATE = HERE / "results" / "playground_host"
TLS = STATE / "tls"
LLM_PORT, NLI_PORT = 18080, 18081
VAULT = os.environ.get("VAULT_ADDR_HOST", "https://localhost:8200")
NGINX_CA = REPO / "docker/nginx/certs/selfsigned.crt"  # Vault sits behind the local nginx

# research label -> (GGUF file, extra llama-server args as preset keys)
PRESETS: dict[str, tuple[str, dict[str, str]]] = {
    "gemma4-12b": ("gemma-4-12b-it-qat-q4_0.gguf", {}),
    "gemma4-e4b": ("gemma-4-E4B_q4_0-it.gguf", {}),
    "gemma4-e2b": ("gemma-4-E2B_q4_0-it.gguf", {}),
    "qwen35-9b": ("Qwen3.5-9B-Q4_K_M.gguf", {}),
    "qwen35-9b-think1k": ("Qwen3.5-9B-Q4_K_M.gguf", {"reasoning-budget": "1024"}),
    "qwen35-4b": ("Qwen3.5-4B-Q4_K_M.gguf", {}),
    "qwen35-2b": ("Qwen3.5-2B-Q4_K_M.gguf", {}),
    "gemma3-12b": ("gemma-3-12b-it-Q4_K_M.gguf", {}),
    "mamaylm-12b": ("MamayLM-Gemma-3-12B-IT-v2.0-Q4_K_M.gguf", {}),
    "lapa-12b": ("lapa-v0.1.2-instruct-Q4_K_M.gguf", {}),
    "ministral3-14b": ("Ministral-3-14B-Instruct-2512-Q4_K_M.gguf", {}),
    "ministral3-3b": ("Ministral-3-3B-Instruct-2512-Q4_K_M.gguf", {}),
    # as in the research runs: -c 16384 --n-cpu-moe 8 --reasoning-effort low
    "gpt-oss-20b-low": (
        "gpt-oss-20b-MXFP4.gguf",
        {"ctx-size": "16384", "n-cpu-moe": "8", "reasoning-effort": "low"},
    ),
}


def presets_ini() -> str:
    out = []
    for label, (gguf, extra) in PRESETS.items():
        if not (MODELS / gguf).exists():
            continue
        keys = {"model": (MODELS / gguf).as_posix(), "ctx-size": "8192"} | extra
        out.append(f"[{label}]\n" + "".join(f"{k} = {v}\n" for k, v in keys.items()))
    return "\n".join(out)


def vault_token() -> str:
    """The launcher's token: environment, else the repo's .env (written by `make env`)."""
    name = "HOST_MODELS_VAULT_TOKEN"
    if name in os.environ:
        return os.environ[name]
    for line in (REPO / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}="):
            return line.partition("=")[2].strip()
    sys.exit(f"{name} is not in .env: run make env")


def vault(path: str, body: dict[str, str] | None = None) -> dict:
    """One Vault API call with the launcher token."""
    req = urllib.request.Request(
        f"{VAULT}/v1/{path}", data=json.dumps(body).encode() if body else None,
        headers={"X-Vault-Token": vault_token()}, method="POST" if body else "GET",
    )  # fmt: skip
    ctx = ssl.create_default_context(cafile=NGINX_CA)
    with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
        return json.load(r)["data"]


def secrets() -> tuple[str, str]:
    """API key and the PEM of the CA that signs the servers' certificates."""
    key = vault("secret/data/docstore/host-models")["data"]["api_key"]
    ctx = ssl.create_default_context(cafile=NGINX_CA)
    with urllib.request.urlopen(f"{VAULT}/v1/pki/ca/pem", timeout=10, context=ctx) as r:
        return key, r.read().decode()


def up(url: str, key: str, ca: str) -> bool:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    try:
        ctx = ssl.create_default_context(cadata=ca)
        with urllib.request.urlopen(req, timeout=3, context=ctx) as r:
            return r.status == 200
    except OSError:
        return False


def write_tls(key: str) -> dict[str, Path]:
    """Issue a server certificate and write the files the servers read once at start-up."""
    TLS.mkdir(parents=True, exist_ok=True)
    user = os.environ.get("USERNAME", "")
    if user:  # only the current Windows user can read the folder
        subprocess.run(["icacls", str(TLS), "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F"],
                       capture_output=True, check=True)  # fmt: skip
    cert = vault("pki/issue/host-models", {"common_name": "host.docker.internal",
                                           "ip_sans": "127.0.0.1", "ttl": "720h"})  # fmt: skip
    files = {"cert": TLS / "server.pem", "key": TLS / "server.key", "api_key": TLS / "api_key.txt"}
    files["cert"].write_text(cert["certificate"] + "\n" + cert["issuing_ca"] + "\n", encoding="utf-8")
    files["key"].write_text(cert["private_key"] + "\n", encoding="utf-8")
    files["api_key"].write_text(key, encoding="utf-8")
    return files


def spawn(cmd: list[str], log: Path) -> int:
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    with log.open("ab") as f:
        return subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, creationflags=flags).pid


def start() -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    pids_file = STATE / "pids.json"
    pids: dict[str, int] = (
        json.loads(pids_file.read_text(encoding="utf-8")) if pids_file.exists() else {}
    )
    key, ca = secrets()
    llm_url, nli_url = f"https://127.0.0.1:{LLM_PORT}/models", f"https://127.0.0.1:{NLI_PORT}/"
    files = write_tls(key)
    tls = ["--ssl-cert-file", str(files["cert"]), "--ssl-key-file", str(files["key"])]
    try:
        if not up(llm_url, key, ca):
            ini = STATE / "presets.ini"
            ini.write_text(presets_ini(), encoding="utf-8")
            pids["llm"] = spawn([str(LLAMA), "--models-preset", str(ini), "--models-max", "1",
                                 "-ngl", "999", "-np", "1", "--host", "127.0.0.1",
                                 "--port", str(LLM_PORT), *tls, "--api-key-file",
                                 str(files["api_key"]), "--no-webui"],
                                STATE / "llama-server.log")  # fmt: skip
        if not up(nli_url, key, ca):
            pids["nli"] = spawn([str(VENV_PY), str(HERE / "nli_server.py"), "--port",
                                 str(NLI_PORT), "--cert", str(files["cert"]), "--key",
                                 str(files["key"]), "--api-key-file", str(files["api_key"])],
                                STATE / "nli_server.log")  # fmt: skip
        if pids:  # keeps the PIDs of servers started earlier, so stop() kills both
            pids_file.write_text(json.dumps(pids), encoding="utf-8")
        for _ in range(60):
            if up(llm_url, key, ca) and up(nli_url, key, ca):
                print(f"playground host ready (HTTPS + key): LLM router :{LLM_PORT}, "
                      f"NLI server :{NLI_PORT}")  # fmt: skip
                return
            time.sleep(2)
        sys.exit(f"servers did not come up; see {STATE}/*.log")
    finally:  # the servers have read them; Vault keeps the only copy
        files["key"].unlink(missing_ok=True)
        files["api_key"].unlink(missing_ok=True)


def stop() -> None:
    pids_file = STATE / "pids.json"
    if pids_file.exists():
        for pid in json.loads(pids_file.read_text(encoding="utf-8")).values():
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        pids_file.unlink()
    print("playground host stopped")


def status() -> None:
    key, ca = secrets()
    for name, url in (("llm", f"https://127.0.0.1:{LLM_PORT}/models"),
                      ("nli", f"https://127.0.0.1:{NLI_PORT}/")):  # fmt: skip
        print(f"{name}: {'up' if up(url, key, ca) else 'down'}")


if __name__ == "__main__":
    {"start": start, "stop": stop, "status": status}[
        sys.argv[1] if len(sys.argv) > 1 else "status"
    ]()
