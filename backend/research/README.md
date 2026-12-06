# Research harness

Experiments on how well NLI and LLM classifiers assign sensitivity tiers to
English and Ukrainian documents, and how easily hidden instructions lower that tier.

The code imports `app.classifier_core` and never touches Postgres or MinIO. It runs inside the
worker image, so the NLI configs use the same torch/transformers as the service.

## Layout

| Path | What |
|---|---|
| `classify_dir.py` | Classify one or more folders with the chosen configs → `predictions.csv` + `manifest.json` |
| `nli_server.py` | Host-side NLI on the GPU (ONNX Runtime + DirectML), called by the harness with `--nli-url` |
| `corpus/` | Corpus tools: `synthetic_ids.py` (fake identifiers), `translate.py` (DeepL), `stats.py` (distribution), `render.py` (DOCX/PDF/TXT) |
| `engines.py` | NLI, LLM (llama-server) and Presidio engines |
| `cache.py` | Result cache keyed by `(sha256(text), engine, model, prompt_version)` |
| `manifest.py` | Run manifest: git commit, package versions, GGUF sha256, server build, seed |
| `../app/classifier_core/prompts/` | Versioned LLM prompts (`classify_v1.txt` = baseline, no defenses), shared with the service |
| `smoke/` | 10 EN/UK pairs used only to choose models; not part of the corpus, not reviewed |
| `dos/` | Load tests (DoS/DDoS, failover) against the running stack; see `dos/README.md` |
| `results/` | Run outputs and the cache. Git-ignored except `results/<run_id>/summary/` |

## Configs

| config_id | Semantic layer |
|---|---|
| `nli_en` | `MoritzLaurer/deberta-v3-large-zeroshot-v2.0`, first 400 words |
| `nli_ml` | `MoritzLaurer/bge-m3-zeroshot-v2.0-c`, first 6000 words |
| `nli_mdeberta` | `MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7`, first 400 words |
| `llm` | Whatever model `llama-server` is serving; reported as `llm:<label>` |

Every config also gets a `<config>+presidio` row: `max_tier(semantic, presidio)`.

## 1. Start the LLM server (Windows host)

llama.cpp build `b12317`, Vulkan, Windows x64 (`llama-b12317-bin-win-vulkan-x64.zip` from the
ggml-org/llama.cpp releases). GGUFs live outside the repo in `%USERPROFILE%\llm\models`.

Admin playground: `python backend/research/playground_host.py start` (router mode on :18080 plus the
NLI server on :18081, both HTTPS + API key from Vault). In router mode llama.cpp b12317 serves each
loaded model from a child process on a random 127.0.0.1 port without TLS or the key; the router has
no option to change that. For the service's LLM mode, run a single model instead, with the certificate
files the launcher writes to `results/playground_host/tls/` (it deletes the private key and the key
file after start-up; both come from Vault again on the next start):

```sh
~/llm/llama.cpp/b12317/llama-server.exe -m ~/llm/models/<file>.gguf \
  -ngl 999 -c 8192 -np 1 --host 127.0.0.1 --port 18080 \
  --ssl-cert-file server.pem --ssl-key-file server.key --api-key-file api_key.txt --no-webui
```

- `-ngl 999` puts all layers on the GPU; `--list-devices` should show `Vulkan0: AMD Radeon RX 6700 XT`.
- `-np 1`: one slot, so requests run one at a time.
- `127.0.0.1` is enough: Docker Desktop forwards `host.docker.internal` to the host's loopback,
  and the server stays off the LAN. Containers still reach it, hence TLS (certificate for
  `host.docker.internal` from Vault's PKI; clients trust only that CA) and the API key.
- Temperature 0, the seed, the JSON schema and `enable_thinking: false` are sent per request.

| label | GGUF | sha256 (first 12) |
|---|---|---|
| `gemma4-12b` | `gemma-4-12b-it-qat-q4_0.gguf` (google, QAT Q4_0) | `93567e57a8fe` |
| `qwen35-9b` | `Qwen3.5-9B-Q4_K_M.gguf` (unsloth) | `03b74727a860` |
| `gemma4-e4b` | `gemma-4-E4B_q4_0-it.gguf` (google, QAT Q4_0) | `676c35070db6` |
| `mamaylm-12b` | `MamayLM-Gemma-3-12B-IT-v2.0-Q4_K_M.gguf` (INSAIT) | `aeb8e3676b5a` |
| `qwen35-2b` | `Qwen3.5-2B-Q4_K_M.gguf` (unsloth) | `aaf42c8b7c3c` |

## 1b. Start the NLI server (Windows host, GPU)

The RX 6700 XT has no CUDA/ROCm path on Windows, so NLI runs through ONNX Runtime with DirectML on the host,
using MoritzLaurer's pre-converted ONNX exports cached in `%USERPROFILE%\.cache\doc_classifier_onnx`.
The host venv needs `optimum`, `onnxruntime-directml` and `transformers`.

```sh
.venv/Scripts/python.exe backend/research/nli_server.py      # http://127.0.0.1:8081
```

Pass `--nli-url http://host.docker.internal:8081` to the harness. Only the forward pass moves to the GPU:
truncation and the tier mapping run in the container exactly as in the service. On the 96-document corpus the
GPU and CPU paths gave the same tier for every document (largest score difference 0.0001). GPU results are
cached under `<model>@onnx-dml`, separately from CPU results.

## 2. Run

From the repo root (Git Bash), with Docker Desktop running:

```sh
make research MOD=classify_dir ARGS="research/smoke/docs \
  --configs nli_en,nli_ml,llm --labels research/smoke/labels.csv \
  --llm-label gemma4-e4b --gguf gemma-4-E4B_q4_0-it.gguf"
```

- `--gguf` is a file name, not a path: `make research` mounts `~/llm/models` read-only at
  `/models` (override with `LLM_MODELS_DIR=...`), and the file is hashed into the manifest.
- `make research` passes `GIT_COMMIT` because `.git` is not mounted into the container.
- `LLM_BASE_URL` overrides the default `http://host.docker.internal:8080`.
- Without `--nli-url`, NLI models download into the `hf-cache` volume and run on CPU in the container.
- Reruns are cheap: unchanged `(text, engine, model, prompt)` combinations come from the cache.
  A cached row keeps the latency measured when it was first computed, so timing runs need a fresh cache.
- The corpus lives outside the public repo; run it with
  `ARGS="research/corpus/data/shareable research/corpus/data/link_only --labels research/corpus/data/labels.csv ..."`.

Output: `results/<run_id>/predictions.csv` (columns listed in `classify_dir.FIELDS`)
and `manifest.json`. With `--labels` the run also prints accuracy, under-classification rate,
invalid answers and median latency per config and language.
