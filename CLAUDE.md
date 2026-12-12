# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a Docker-based deployment of **Open WebUI** (v0.6.43) with **Ollama** (v0.40.6) as a local LLM inference backend, plus a CPU-based reranking fallback. The setup is designed for a multi-GPU NVIDIA host with GPU passthrough.

**Ollama moved from 0.19.0 to 0.40.6 on 2026-10-20** on Michael's release (fA-1579). This was not a
version bump but an **engine change**: 0.19.0 ran `gemma3` (medgemma), `qwen35`, `qwen35moe` and
`nomic-bert` on ollama's *own* Go engine, and from 0.30.0 that engine is gone — everything goes
through llama-server. 5 of 12 clinical answers changed as a result, and **no parameter brings the
old ones back**. The clinical reference set was re-created under 0.40.6; the rollback path and the
per-architecture reasons are written out above the `image:` line in `docker-compose.yml`.
Beware on the way back: `gpt-oss:20b` cannot be read by 0.40.x at all.

- **Open WebUI**: Full-stack AI chat/RAG web application (Python/FastAPI backend + TypeScript/SvelteKit frontend)
- **Ollama**: Local LLM inference engine with NVIDIA CUDA support
- **tei-rerank**: Text Embeddings Inference on CPU (`bge-reranker-v2-m3`) — failover for GX-10
- **tei-embed**: same image, `bge-m3` — **switched off 2026-10-20** (fA-1311/fA-1575: 0 requests in
  30 days, endpoint disabled since 2026-10-13). Kept behind a compose profile, not deleted:
  `docker compose --profile aus up -d tei-embed` brings it back. Port 8001 answers nothing today.
- **rerank-adapter**: Translates OpenAI `/v1/rerank` to TEI `/rerank` so the coordinator sees one format
- **Networking**: All containers communicate over a custom Docker bridge network (`openllm-net`)

## Who listens where

Read this first when something is "suddenly unreachable". **Exactly one** service deliberately
does not answer on the practice LAN: the monitoring dashboard. From a LAN host other than
`192.168.7.30` a dead `:3002` is intended behaviour, not a fault. Measured 2026-09-13, re-measured
2026-11-25; re-measure with `sudo ss -tlnp` rather than trusting this table.

**What `ss` shows beyond this table, so a mismatch is not read as a gap** (measured 2026-12-09):
`22` sshd, `53` systemd-resolved on `127.0.0.53`/`.54`, two high ports from `tailscaled` bound to
the `tailscale0` interface only, and — while an agent session is open — one high port of the agent
process itself on `127.0.0.1`. None of those is a stack service and none is exposed beyond
localhost or the tailnet. The table covers the stack; it is not a full port inventory.

| Port | Service | Bound to | LAN? | Set in |
|---|---|---|---|---|
| 11434 | ollama | `0.0.0.0` | yes | `BIND_IP` in `.env` |
| 11435 | ollama-logproxy | `0.0.0.0` | yes | `BIND_IP` in `.env` |
| 11436 | **ollama-backup** (ollama 0.40.21, Qwen4) | `0.0.0.0` | yes | `BIND_IP` in `.env`, service `ollama-backup` |
| 3002 | monitoring dashboard/API | tailnet **and** `192.168.7.130` | only from `.30`, only 2 paths | `[api] host` / `lan_*` in `monitoring/config.toml` |
| 3000 | openwebui | `0.0.0.0` | yes | `BIND_IP` + `OPENWEBUI_PORT` in `.env` |
| 8001 | tei-embed | — | **off since 2026-10-20** | `profiles: ["aus"]` in `docker-compose.yml` |
| 8082 | rerank-adapter | `0.0.0.0` | yes | `BIND_IP` in `.env` |
| — | tei-rerank | container network only | no | reached through rerank-adapter |

**`:11436` ist ein zweites ollama, und zwar absichtlich** (fA-2725, Michael 2026-12-09). It runs
**0.40.21** while the clinical service stays on **0.40.6** — because Qwen4 as a GGUF loads only on
0.40.21 (`unknown pre-tokenizer type: 'qwen4'` on 0.40.6), and 0.40.21 is rejected for the clinic
(fA-2701: 33 of 60 reference answers shift, and `stabilisieren()` no longer holds there). Four
things about it differ from every other service here, each on purpose:

- **It does not start with `docker compose up -d`.** `profiles: ["backup"]`; bring it up with
  `docker compose --profile backup up -d ollama-backup`.
- **`restart: "no"`** — it does *not* come back by itself after a reboot. It holds 23.4 GiB of the
  24 GB card while loaded, which would push the clinical model out unnoticed.
- **Its own model store** (`ollama-backup/`, 96 GB, gitignored). A 0.40.21 instance never writes
  into the clinical blob tree the four reference sets depend on.
- **No reference set of its own, yet.** It is reachable so it can be *checked*, not so it can be
  *used*; as long as no capability row points at it, nobody calls it on their own.

Measurement knobs are env vars, not file edits: `BACKUP_GPUS` (which cards — `0` pins it to the
3090 Ti), `BACKUP_KV`, `BACKUP_GPU_OVERHEAD`, `BACKUP_KEEP_ALIVE`.

**The "76 % faster when pinned" that stood here does not carry, and the correction is measured**
(2026-12-11, fA-2829). It came from fA-2725's four throughput runs — 4.1 Tk/s over both cards
against 7.2 Tk/s on card 0 — and those ran on `qwen4:35b-a3b-q4_K_M` from the **ollama registry**
(41 layers, sampling baked in), not on ti11's ggml-org file (40 layers) that the clinical service
runs today. That same ticket already retracted those four numbers for being the wrong artifact.
Today's production artifact decodes at **87–89 Tk/s spread over both cards** (llama-server's own
`eval time`, four requests, 3.5k–27.7k prompt tokens) — twelve times the pinned figure of that
run, so the percentage cannot be transferred. The reason GPU 1 is expected to cost something
stands (PCIe 4.0 x4, no P2P), but **how much it costs this artifact is unmeasured**: there is no
pinned-against-spread run on it, on either instance. Do not quote a number for it until there is.

**Where the line runs** (fA-850, Michael 2026-09-13) — the practice LAN counts as trusted, so
services are not hidden from it merely for looking exposed. What is kept off it is **disclosure,
not capability**:

- `:3002` publishes data that exists nowhere else on the network — model names, client
  addresses, a timeline — with no authentication. Closing it removes real read access, and
  nothing in the LAN ever consumed it.
- `:11435` was briefly moved off the LAN on the same day and moved back. It only proxies to
  `:11434`, which stays open and carries LAN load (ti-10, CT117). Closing the proxy prevented
  no capability whatsoever; it only looked like a security gain. Either the LAN is trusted —
  then this port may sit there too — or it is not, and then `:11434` is the piece of work,
  not this one.

Applying that rule to something new: ask whether it lets someone **read** something the network
does not otherwise expose. If yes, keep it on the tailnet. If it only re-exposes what `:11434`
already offers, leave it with the others and do not pretend otherwise.

**The rule applied, 2026-11-25 (fA-2224, Michael's release):** the OCR worker moving from TI-10
to CT130 (`192.168.7.30`) reads the monitor to decide whether to abort a call and how to classify
an error — without it, that stack writes different DB rows (it does not fail, it answers
differently). CT130 has no tailnet and is not to get one. Resolved in fA-850's own terms — what is
kept off the LAN is **disclosure, not capability** — so `:3002` now has a **second listener**:

| | `100.121.5.76:3002` (tailnet) | `192.168.7.130:3002` (LAN) |
|---|---|---|
| sources | any | **only** `192.168.7.30` |
| paths | everything | **only** `/api/gpu/live`, `/api/stalls` |

The dashboard HTML, `/api/requests` (client addresses, models, a timeline), `/api/system` and the
stack dumps stay tailnet-only. Residual disclosure, knowingly accepted: `/api/stalls` carries
`client_ip` and `model`.

Three decisions worth keeping:

- **Not `0.0.0.0`.** `ThreadingHTTPServer` binds exactly one address, so the second address is a
  second server in the same process — and `0.0.0.0` would have hung the port on the Docker
  bridges too.
- **Not a firewall rule.** This host has **no** filter rules of its own (`ufw inactive`, `INPUT
  policy ACCEPT`, only the `ts-input` and `DOCKER` chains). A first `nft` rule would have needed
  its own persistence machinery. The limit rides with the service, is configured in
  `config.toml`, and is in git.
- **The source check sits in `verify_request`,** before the handler: a non-allowed address gets
  the connection closed with no request line read. The path check is an **exact** match, so
  `/api/stalls` does not also open `/api/stalls/<id>/stack`.
- **An empty allowlist does not mean "all".** With `lan_host` set but `lan_allow` or `lan_routes`
  empty, the second listener does not start and says why. Without `lan_host` the service behaves
  exactly as before, so other hosts of the fleet are unaffected.

Prove it with `python3 tests/probe_lan_lauscher.py` (16 checks, no inference, does not touch the
running service). Control switch: `PROBE_OHNE_BEGRENZUNG=1` runs the same cases against a plain
`ThreadingHTTPServer`, and then the six cases named in the probe's header **must** go red —
measured 2026-11-25: without the path list, `/api/stalls/1/stack` and `HEAD /serve.py` answer
**200**, which is what the list is load-bearing for.

**Symptom → cause:**

- *`192.168.7.130:3002` closes the connection without an answer* — intended, and it is the
  **source** being rejected, not the port being shut: only `192.168.7.30` is allowed. Note the
  difference from before — *connection refused* now means the listener is **not running**, while
  a closed connection means it is running and rejected you. From ti-30 itself, and from the
  containers, you get rejected too; that is the control case.
- *`192.168.7.30` gets 404 on `/`, `/api/requests` or a stack dump* — intended, exact path list.
  Only `/api/gpu/live` and `/api/stalls` are carried there; use the tailnet address for the rest.
- *`127.0.0.1:3002` refused* — also intended: each `ThreadingHTTPServer` binds exactly **one**
  address, and the two bound addresses are the tailnet and the LAN one. `tests/stack_check.py`
  follows `[api] host` instead of assuming localhost, so the check does not report a healthy
  service as dead.

**To undo** (one line, no rebuild):

```bash
# dashboard back onto the LAN: monitoring/config.toml -> [api] host = "0.0.0.0"
# LAN listener off again: delete lan_host/lan_allow/lan_routes from [api]
sudo systemctl restart ollama-dashboard
```

## Common Commands

### Docker Operations

```bash
# All commands assume you are in the deployment root (DATA_ROOT in .env).
cd "$DATA_ROOT"                     # default: /srv/Container
docker compose up -d                # Start all services
docker compose down                 # Stop all services
docker compose logs -f openwebui    # Follow Open WebUI logs
docker compose logs -f ollama       # Follow Ollama logs
docker compose restart openwebui    # Restart Open WebUI
docker exec -it openwebui bash      # Shell into Open WebUI container
docker exec -it ollama bash         # Shell into Ollama container
```

### Ollama Model Management

```bash
docker exec ollama ollama list          # List installed models
docker exec ollama ollama pull <model>  # Download a model
docker exec ollama ollama rm <model>    # Remove a model
docker exec ollama ollama ps            # Show running models (VRAM usage)
```

### Operational Checks (`tests/`)

```bash
python3 tests/stack_check.py            # is the machine fit for the day? 24 checks, ~1 min
python3 tests/stack_check.py --schnell  # same without inference (triggers no model load)

# "Same question, same answer?" — the thing the eval-gate does NOT cover.
python3 tests/clinical_baseline.py --rauschboden   # is the set reproducible at all?
python3 tests/clinical_baseline.py --anlegen       # write the reference
python3 tests/clinical_baseline.py --vergleichen   # check against it after any change

python3 tests/tei_acceptance.py         # embeddings/reranker vs. the GX-10 reference
```

**Run `clinical_baseline.py --vergleichen` after every change to engine, model tag or context
length.** Those change answers without failing, so nothing else catches them. The prompt order is
part of the reference: the model is deterministic, but the answer depends on the slot's prefix
cache — the same prompt repeated back-to-back reproducibly yields a *different* answer than the
same prompt asked once. Do not re-run single entries in isolation.

Since `9040b8b` the script runs **one unscored pass first** (`stabilisieren()`), so the slot state
is fixed before measuring and a cold container no longer differs from a warm one. That costs
100–110 s per check run. `PROBE_OHNE_STABILISIERUNG=1` switches it off, and then a cold
`--vergleichen` **must** go red on `terminologie-1` — that is the control case. A red result there
is a real finding again; the earlier note "a red after a restart is known and harmless" no longer
applies.

**On 0.40.21 the unscored pass is superfluous, and that is measured, not assumed** (2026-12-09,
fA-2794). On a mirror container carrying *exactly* this service's settings — the environment diff
against it was empty, only the engine version differed — five runs of medgemma (cold, disturbed,
with unload, without unload, and the control case **without** stabilizing) reported the **same
three** deviations, the control case included. So the cold/warm divergence is gone there; on
0.40.6 it is present and the control case goes red. Keep the pass: it is load-bearing here and
merely costs 100–110 s there, and one check that holds on both versions is worth more than 100
saved seconds. Why the divergence disappears is **open** — the obvious prefix-cache explanation was
checked and refuted, because the log line `forcing full prompt re-processing` appears in *both*
versions (244 times under 0.40.6, 95 under 0.40.21). The same effect is absent altogether on a
single-GPU host (ti11, V100: with and without the pass, 12/12 identical, fA-2765), so it is
machine-specific, not model- or engine-specific.

**And it only holds in an undisturbed window.** The unscored pass fixes the slot state, but a
*different* model called in between evicts this one, the slot starts over, and what then gets
measured is the **un**stabilized branch — reported as exactly the entry the control case
produces. Measured 2026-12-08 (fA-2701): 18 production calls on `qwen3.6:35b-a3b-q4_K_M` fell
into a medgemma check run, `stabilisieren()` took **510 s** instead of the usual 99 s, and
`terminologie-1` came back red — on an engine against which the same set had been 12/12 green
three hours earlier. The practice paid too: those 18 calls took 30–90 s instead of 1.4 s, and the
red regression smoke they caused halted a rollout (fA-2705). So: compare when no other large
model is being called, and afterwards ask the monitoring DB whether a call from the
production caller fell into the measurement window (the probe script names its address; this file
deliberately does not, because this repo leaves the house) — **a disturbed run does not count, green or
red**. The quiet window on this host is **00–04 UTC** (zero requests in 14 days, measured
2026-12-08); a gap during practice hours is not one (on 2026-12-08 at 13:05 the production side
was quiet for 15 min only because a rollout was halted).

**Counter-test, 2026-12-08 21:13–21:17 UTC in the quiet window** (fA-2701): same model, same
engine, same reference, nothing else called — **12/12 identical**, and `stabilisieren()` took
**102.5 s**, back in line with the 99 s of an undisturbed run. Zero production calls fell into the
window; that was checked against the monitoring DB *after* the run, and the result would have been
discarded either way had one been there. So the red entry was the disturbance, and a real finding
on 0.40.6 is ruled out.

What is still not *observed* is the eviction itself on the slot: it is established by exclusion
plus the pre-run time (102.5 s undisturbed against 510 s disturbed), because `ollama ps` shows the
state now, not the history. A run with 12 production calls in its window was green, so the
distinguishing factor is "a large model in rotation", not "load".

**One reference per model.** `BASELINE_MODEL=<tag>` runs the same 12 prompts against another model
and writes/reads `clinical_baseline_results_<tag>.json`; without the variable everything behaves
exactly as before and uses `clinical_baseline_results.json`. The per-model filename is a **fix**,
not a feature: the variable existed before while the reference path was fixed, so switching the
model and running `--anlegen` silently overwrote the clinical reference. A foreign model can no
longer write that file — it aborts, even via `BASELINE_REFERENZ`.

Four **runnable** reference sets exist, all created under 0.40.6 and each carrying its model
digest; a fifth is dormant:

| Model | why it has one |
|---|---|
| `alibayram/medgemma:27b` | the clinical model (2026-10-20) |
| `gemma3:27b`, `qwen3.5:27b`, `qwen3.6:35b-a3b-q4_K_M` | same engine change as medgemma, and more traffic — Michael 2026-11-03: "Ja, die drei gehören dazu" (fA-1579) |
| `gemma2:2b` | **dormant since 2026-12-08**: the model was deleted on Michael's word (fA-2707 — not called once in 30 days outside tests). Its reference file stays in place on purpose, but the set cannot be run. What is gone with it is the cheap 2-minute pre-check of an engine change — the next one costs a full pass against the three big sets. Re-pulling the tag does not silently restore it: whether the digest is the same is unverified, and a reference only holds for the digest it names |

Only `gemma3:27b` and medgemma actually depend on the slot state — for `qwen3.5` and `qwen3.6` the
stabilizing control case stays **green**, because cold and warm answers are identical there anyway.
Their references are therefore backed by a different control: one signature bent in a copy of the
reference must make `--vergleichen` report exactly that entry.

**Three of these sets are not clinical, and the `clinical_` in the filename misleads** (Michael,
2026-12-09). The sets were created because of the **engine** change, not because of the clinic:

| Reference set | what the model actually does | clinical? |
|---|---|---|
| `qwen3.6:35b-a3b-q4_K_M` | Michael's own mail: `email_einordnen` (num_ctx 768) and `email_uebersetzen` (num_ctx 8192), temperature 0.1 | **no** — his words: "unkritisch" |
| `gemma3:27b` | splitting receipts into pages inside the OCR chain | **no**, and it is to be replaced anyway |
| `qwen3.5:27b` | the clinic **and** the OCR chain (document extraction, classification) | **yes, both** |
| `alibayram/medgemma:27b` | the clinic | **yes** |

Consequences worth keeping. An engine change touches **two** clinical models, not eight: of 6,279
successful calls in 30 days at most 799 are clinical (12.7 %), so a medical review covers **24**
answers, not 60. Before repeating any sentence of the form "N of 60 reference answers changed",
check which of them are clinical at all. `qwen3.5` needs a **second, non-clinical** task set for
its chain work — its clinical set does not cover it and would stay green. And new sets must never
be named `clinical_*`; the existing `gemma3` file is **not** renamed, because changing a reference
path is exactly the kind of edit that fails silently — its role is recorded here instead.

### Inside the Open WebUI Container

```bash
# Backend (Python/FastAPI)
cd /app/backend
python -m pytest                        # Run all backend tests
python -m pytest test/apps/webui/routers/test_chats.py  # Run single test file
python -m pytest -k "test_name"         # Run test by name

# Frontend (TypeScript/SvelteKit)
cd /app
npm run dev                             # Dev server with HMR
npm run build                           # Production build
npm run test:frontend                   # Vitest unit tests
npm run lint                            # All lints (frontend + types + backend)
npm run lint:frontend                   # ESLint
npm run lint:types                      # Svelte type checking
npm run lint:backend                    # Pylint
npm run format                          # Prettier (frontend)
npm run format:backend                  # Black (backend)
```

## Architecture

### Container Layout

```
$DATA_ROOT/                          # default /srv/Container, set in .env
├── docker-compose.yml               # Service orchestration (ollama, tei-embed, tei-rerank,
│                                    #   rerank-adapter, openwebui)
├── .env                             # Bind IPs, GPU UUID, ports, project name (gitignored)
├── .env.example                     # Template for .env
├── ollama/                          # Ollama data volume (models, history) [gitignored]
├── tei-embed/                       # TEI embedding model cache [gitignored]
├── tei-rerank/                      # TEI reranker model cache [gitignored]
├── openwebui/                       # Open WebUI data volume (DB, uploads, cache, vector_db) [gitignored]
└── monitoring/                      # Lightweight monitoring + REST API (SQLite, 30d retention)
    ├── config.toml                  # Per-host config (host_id, paths, thresholds) [gitignored]
    ├── config.example.toml          # Template — install.sh creates config.toml from this
    ├── db.py                        # Schema (4 tables) + connect() helper
    ├── monitor.db                   # SQLite DB
    ├── collectors/
    │   ├── gpu.py                   # nvidia-smi delta-logger (systemd: ollama-gpu-logger)
    │   ├── ollama_logs.py           # Docker-log parser (systemd: ollama-log-parser)
    │   ├── process.py               # /proc/<pid>/stat for serve+runner (systemd: ollama-process-logger)
    │   └── stall_detect.py          # Hang detection + gdb/proc stack capture (systemd: ollama-stall-detector)
    ├── api/
    │   ├── serve.py                 # HTTP server (systemd: ollama-dashboard, port 3002)
    │   └── dashboard.py             # HTML generator with stall markers
    ├── stalls/                      # .txt stack dumps from stall_detect (30d retention)
    ├── report.py                    # CLI reporting (summary, models, gpu, clients, busy, status)
    └── install.sh                   # idempotent, host-detecting; writes systemd units + sudoers
```

### Open WebUI Internal Structure (inside container at /app)

**Backend** (`/app/backend/open_webui/`):
- `main.py` — FastAPI app entry point, mounts all routers
- `config.py` / `env.py` — Configuration and environment variable handling
- `routers/` — API endpoint handlers (~25 modules: chats, auths, models, files, knowledge, ollama, openai, retrieval, audio, images, etc.)
- `models/` — SQLAlchemy ORM models (~18 modules: users, chats, messages, files, knowledge, tools, functions, etc.)
- `socket/main.py` — Socket.IO WebSocket server for real-time updates
- `utils/middleware.py` — Request/response middleware (handles streaming proxy to LLM backends)
- `retrieval/` — RAG pipeline: document loaders, embedding models, vector store backends, web scrapers
- `utils/tools.py` — Tool/function execution engine
- `utils/mcp/` — Model Context Protocol support
- `internal/db.py` — SQLAlchemy engine setup; supports SQLite (default), PostgreSQL, MySQL
- `migrations/` — Alembic database migrations

**Frontend** (`/app/src/` — SvelteKit):
- Svelte 5 + SvelteKit with Vite
- Tailwind CSS 4, TipTap rich text editor, CodeMirror code editor
- Socket.IO client for real-time chat streaming
- i18next for localization

### Key Architectural Patterns

- **Multi-provider LLM abstraction**: Unified API layer proxying to Ollama, OpenAI, Anthropic, Google, Azure
- **RAG pipeline**: Document ingestion → chunking → Sentence-Transformers embeddings → ChromaDB vector store → BM25 + reranking
- **Plugin system**: User-uploadable Python functions/tools executed in RestrictedPython sandbox
- **Auth**: JWT sessions, OAuth2 (via Authlib), optional LDAP, role-based access control with user groups

## Configuration

Key environment variables (set in `.env` or `docker-compose.yml`):

| Variable | Current Value | Purpose |
|---|---|---|
| `OLLAMA_CONTEXT_LENGTH` | 131072 | Global context window for all Ollama models (128k = DIWA split-pool spec) |
| `OLLAMA_NUM_PARALLEL` | 2 | Requested slots per model. **Not always honoured** — see below |
| `OLLAMA_MAX_LOADED_MODELS` | 2 | Max models in VRAM simultaneously |
| `OLLAMA_MAX_QUEUE` | 16 | Requests wait instead of forcing a model unload |
| `OLLAMA_KEEP_ALIVE` | 10m | Unload idle models after 10 min |
| `OLLAMA_DEBUG` | 1 | Detailed request logging (model, tokens, timings) — the monitoring log parser depends on it |
| `OLLAMA_FLASH_ATTENTION` | 1 | Reduces KV-cache VRAM by ~30-50% |
| `OLLAMA_GPU_OVERHEAD` | 2147483648 | 2 GiB VRAM reserved for system/driver overhead |
| `OPENWEBUI_PORT` | 3000 | External port mapped to container's 8080 |
| `OLLAMA_BASE_URL` | http://ollama:11434 | Internal Docker network URL for Ollama |

**Parallel slots: measured, not configured.** `OLLAMA_NUM_PARALLEL=2` is a request, not a
guarantee. Ollama silently drops to 1 slot when the model plus its KV cache would not fit — no
error, no warning-level log, only `runner.parallel=1` at DEBUG. Measured 2026-08-09 on this host:
`qwen3.6:35b-a3b-q4_K_M` (31.4 GB) gets **1** slot, `alibayram/medgemma:27b` (16 GB) gets **2**.
Test it, do not read it: fire two concurrent requests against a warm model and compare aggregate
throughput to a single stream — identical throughput plus one request waiting the other out means
one slot. Related: the two models do not fit in VRAM together (31.4 + 16 GB > 40 GB usable), so
loading one evicts the other; a cold load costs ~92 s.

**`mistral-nemo:12b` does not load at the server default at all** (fA-1834, measured
2026-10-20, pre-existing on 0.19.0): a call without its own `num_ctx` dies with *"model
requires more system memory (45.1 GiB) than is available (35.0 GiB)"* while 21.1 GiB sat free
on the GPU — `131072 × 2 slots` as a sum. With `num_ctx=8192` it loads instantly. All 58 real
calls in two weeks were HTTP 200, so the callers set their own context; it only bites whoever
omits it. Dropping the page cache does **not** help (measured: 28 GiB free, still fails) —
ollama counting available RAM as `MemFree + SwapFree` is real but is not the cause here.

**Context limit: Ollama truncates silently — to HALF the context, not to the context.**
Prompts beyond the context produce no error: the server throws away the front of the prompt,
answers HTTP 200, and keeps roughly `n_keep + (num_ctx − n_keep)/2` tokens. Re-measured
2026-11-04 on 0.40.6 (fA-1859), with `num_ctx` sent per request:

| `num_ctx` sent | true input | `prompt_eval_count` | ratio |
|---|---|---|---|
| 2048 | 4635 | 1027 | 0.501 |
| 4096 | 4635 | 2051 | 0.501 |
| 8192 | 4635 | 4635 | fits, so nothing is cut |

Same ratio for `gemma2:2b` and `phi3:3.8b`, so it is the server (one `llama-server` for every
model since 0.40.6), not the model.

**It is an edge, not a ceiling** (corrected by TI-NAS-07-QS3 on 2026-11-04 from this very
table — the 8192 row proves it: 4635 tokens are *above* half of 8192 and were not cut):

    input ≤ num_ctx    arrives unchanged
    input > num_ctx    cut to n_keep + (num_ctx − n_keep)/2 — so you lose everything above
                       roughly HALF, not just the overhang

For `num_ctx=131072` that means 100k tokens arrive whole, while 140k tokens arrive as ≈ 65538:
74k lost, not 9k. The failure is harmless below the edge and brutal just above it. Do not read
this as "truncation starts at 65k".

The earlier note here — "bills exactly 131072 prompt tokens", measured 2026-08-07 on 0.19.0
(eval-gate P6) — no longer describes what happens either.

**There is no usable marker.** `prompt_eval_count` only helps a caller who knows the true token
count, and there is no tokenizer endpoint (`/api/tokenize` → 404 on 0.40.6). In the DEBUG log
the line `slot … new prompt, n_ctx_slot = 2048, n_keep = 4, task.n_tokens = 1027` carries the
*truncated* count, and `slot release: … truncated = 0` reads **0 even for a truncated
request** — a field with the right name that stays 0 when it happened.

**Two different numbers are both called "prompt tokens", and the log carries the one you
probably don't want** (measured 2026-12-11 on 0.40.21, fA-2807/fA-2829). `prompt_eval_count` in
the API reply is the **full** prompt length; the log line `prompt eval time = … / N tokens`
counts only the tokens actually **re-computed**, so a prefix-cache hit makes it collapse. In a
115-run batch window, 14 of 119 requests had the two diverge — 12 of them repeats of the same
prompt, where the file said 3,910–4,527 and the log said **1, 2, 3 or 5**. A production request
the same morning: 16,602 tokens in the reply, **4** in the log. Neither number is wrong; they
count different things. Read a prompt length from the reply, not from the log, and when a
result file carries such a column, write down which of the two it holds — 5 instead of 4,527
looks like a short case, not like an error.

**A truncation parks the value, it does not spread it** — which makes it checkable after the
fact, without `done_reason` and without the `truncate: false` switch. The cut lands
deterministically at `n_keep + (num_ctx − n_keep)/2`: **4,098** at `num_ctx 8192`, **65,538** at
131072. So a set of runs with no `prompt_eval_count` anywhere in a narrow band around that
figure provably had nothing cut, and conversely several runs reporting *exactly* that figure are
the signature of the cut, not a coincidence. Used 2026-12-11 to establish, from 66 distinct
values with none between 4,080 and 4,110, that no case of a 100-run clinical batch was
truncated — and cross-checked against 50 counts measured independently through the
`truncate: false` oracle, which agreed in 50 of 50.

**What does work: `truncate: false` in the request body** turns the silent cut into
`HTTP 400 {"error":"request (4635 tokens) exceeds the available context size (2048 tokens), try
increasing it"}`. The same request below the limit still answers 200, so the switch does not
simply always reject. The error names the **true** token count regardless of `num_ctx`, which
makes `num_ctx: 8, num_predict: 1, truncate: false` an exact tokenizer — per model, since the
same text is 4635 tokens for `gemma2:2b` and 6515 for `phi3:3.8b`.

**Two limits on that tokenizer, both measured 2026-12-09 (fA-2807).** First, ollama silently
raises a very small `num_ctx` to **256**, on *both* 0.40.6 and 0.40.21 — sent 1, 8, 64 or 128, the
rejection reports a cap of 256, while 256, 512 and 1024 pass through. A prompt under roughly 256
tokens therefore answers 200 and yields **no** count; above it the 400 arrives in **0.0 s**, so the
count costs no prefill, which is what makes it usable as a gate. Second, **it is model-dependent**:
for `qwen3.6:35b-a3b-q4_K_M` the switch does not work at all. The same 8040-character text that
medgemma reports as 1930 tokens — and that medgemma truncates to 259 at a cap of 512 — runs through
`qwen3.6` **in full** (`prompt_eval_count` 1932) at caps of 256, 512 and 4096 alike, with and
without `truncate: false`, and the 22-second load times show a reload did happen. So neither the
rejection nor the half-truncation applies there. Why is unmeasured; suspects are the MoE
architecture and the single-slot cut. Anything built on this switch must therefore be verified
**per model**, and `prompt_eval_count` from the reply is the more reliable source. There is no
token endpoint either way: `/api/tokenize`, `/api/detokenize`, `/api/count_tokens`, `/v1/tokenize`
and `/tokenize` all answer 404 `text/plain` on both versions, and `/api/embed` answers 501.

**On the output side it is a silent context shift, not an abort.** Input 1198 tokens plus
`num_predict: 2000` at `num_ctx: 2048` returns HTTP 200 with `eval_count: 2000` — 1150 tokens
over the limit — and the log says `slot context shift, n_keep = 5, n_left = 2042,
n_discard = 1021`. The `done_reason: 'length'` comes from `num_predict`, not from the context,
so it is no marker either.

**Thinking is the default, and `think` leaves a measurable marker** (fA-2500/fA-2502,
measured 2026-11-30). `qwen3.5:27b` reports the capability `thinking` (RENDERER/PARSER
`qwen3.5`). Omitting the `think` key behaves **exactly like `think: true`** — measured on
the same question: without the key the reply carries a `thinking` field of 2,099 characters,
burns the whole `num_predict: 600` (`done_reason: length`) and leaves 149 characters of
answer; with `think: false` the same question is finished after 126 tokens
(`done_reason: stop`, 540 characters). So a `num_predict` cap **without** `think: false`
turns a loud timeout into a silent empty field with HTTP 200.

The marker, for reading a past request after the fact: `think: false` makes ollama's
qwen3.5 renderer insert an empty thinking block, which costs a **constant +11 characters
and +2 tokens** in the prompt the server builds — independent of message length (measured
three times, 88→99 and 149→160 characters). That is how the 11:06 incident was decided
retroactively: its `prompt_len` of 28,826 / 9,472 tokens matched the `think: false` form of
the identical body (28,815 / 9,470 without the key), cross-read from both ends.

**Why a marker was needed at all: the DEBUG log carries no request body.** Per request
ollama logs only `msg="llama-server completion request" media=0 prompt_len=N` — no
`options`, no `think`, no `keep_alive`. The lines that do mention thinking
(`init: chat template, thinking = 0`, `template selection … chat_template="[tools thinking
…]"`) fall at **load** time and only say what the model can do. Anything about a single
call's parameters has to be inferred from the prompt length, or it is unmeasured — say so
rather than guessing.

Related, from the same incident: a 300 s wall clock on the caller's side allows roughly
`(300 − prompt_seconds) × 43` ≈ **12,700** tokens for `qwen3.5:27b` on this host (43.1 t/s,
stable over five minutes). A `num_predict` budget above that can never bind — the clock
always wins, and the two limits do not know about each other. The 11:06 run produced 12,580
tokens and was still going.

One level down the same applies: both TEI containers run with `--auto-truncate`. Telltale sign
in the monitoring DB: `prompt_tokens` stuck at exactly half the slot size.

## Monitoring

Lightweight local monitoring via Python scripts + SQLite (no Prometheus/Grafana).

### Web-Dashboard (Port 3002)

```
http://<server-ip>:3002          # 24h (default)
http://<server-ip>:3002/?h=1     # letzte Stunde
http://<server-ip>:3002/?h=24    # letzte 24 Stunden
http://<server-ip>:3002/?h=168   # letzte 7 Tage
http://<server-ip>:3002/?h=720   # letzte 30 Tage
```

Charts: GPU VRAM, GPU utilization %, temperature/power, requests/hour, model distribution, prompt tokens vs duration.
**Reachable over Tailscale only** — `<server-ip>` above means the tailnet address, not the LAN
one. The LAN listener added in fA-2224 carries neither the dashboard nor these query parameters:
it answers `/api/gpu/live` and `/api/stalls`, and only for `192.168.7.30`. The bind comes from `[api] host` in `monitoring/config.toml`, not from `BIND_IP`. See
"Who listens where" below before concluding the dashboard is down.

### CLI Reports

```bash
# Run from monitoring/ directory; commands accept an optional hours arg.
python3 monitoring/report.py summary      # Overview last 24h
python3 monitoring/report.py models       # Model usage (7d)
python3 monitoring/report.py gpu          # GPU metrics (24h)
python3 monitoring/report.py clients      # Client IPs (7d)
python3 monitoring/report.py busy         # Busiest hours (7d)
python3 monitoring/report.py status       # DB status
# Hours arg: report.py gpu 48
```

### Systemd Services

```bash
sudo systemctl status ollama-gpu-logger    # nvidia-smi alle 10s, delta-only
sudo systemctl status ollama-log-parser    # Folgt Ollama Docker-Logs
sudo systemctl status ollama-dashboard     # Web-Dashboard auf Port 3002
```

### Datenbank-Schema

**`gpu_metrics`**: timestamp, gpu_id, gpu_name, vram_used_mib, vram_total_mib, utilization_gpu, temperature, power_draw_w
**`ollama_requests`**: timestamp, client_ip, method, endpoint, status, duration_ms, model, prompt_tokens
**`system_metrics`**: timestamp, proc_role (serve/runner), host_pid, cpu_percent, rss_mib, num_threads, host_load1, host_mem_used_mib
**`stall_events`**: id, start_ts, end_ts, gpu_id, vram_used_mib, ollama_serve_cpu, ollama_serve_rss_mib, model, stack_path, request_active, confidence (strict/loose/ghost), mode (A/B), max_util_recent, client_ip, notes

### REST API (Port 3002)

- `GET /api/health` — `{ok: true, host: ...}`
- `GET /api/stalls?since=&at=&overlapping=A,B&confidence=&mode=&client_ip=&limit=` — filtered stall_events (open if `end=null`)
- `GET /api/stalls/<id>/stack` — plain-text stack dump
- `GET /api/requests?model=&since=&until=&endpoint=&client_ip=&status=&min_duration_ms=&max_duration_ms=&limit=` — filtered ollama_requests
- `GET /api/system?since=ISO` — system_metrics time series
- `GET /api/gpu/live` — fresh nvidia-smi snapshot (queries device directly, always current)
- `GET /api/gpu/series?since=&gpu_id=` — gpu_metrics time series (delta-logged: rows only when values change)

Stall confidence levels (run in parallel, highest-conf wins):
- `strict`: `vram>1GiB AND util<=5% AND power<=50W AND serve_cpu>=50%` for 6 polls (30s)
- `loose`: same shape with `power<=75W`, satisfied for 80% of last 30s sliding window
- `ghost`: `vram>1GiB AND util<=5% AND request_active AND serve_cpu<50%` for 30s (opposite signature — request accepted but nothing running anywhere)

Stall mode (orthogonal to confidence):
- `A` = stream-then-stall (GPU produced decode work in last 60s before stall — partial output may exist)
- `B` = silent (no GPU activity in last 60s — nothing to recover)

### Details

- **GPU Logger**: Pollt `nvidia-smi` alle 10s, schreibt nur bei Wertaenderung (Delta-Logging)
- **Log Parser**: Folgt `docker compose logs ollama`, extrahiert Modell, Prompt-Tokens, Dauer, Client-IP. Erkennt sowohl offizielle Modelle (`library/`) als auch Community-Modelle (z.B. `alibayram/medgemma`).

  **Woher der Modellname kommt — und warum er vor dem 30.11.2026 teils falsch ist**
  (fA-2503). Die GIN-Zeile einer Anfrage nennt kein Modell; der Name wird aus den
  Scheduler-Zeilen davor erschlossen. Bis 30.11.2026 war die einzige Quelle
  `runner.name=registry.ollama.ai/…`. 0.40.6 schreibt dieselben Meldungen aber in
  44 von 192 Fällen **ohne** dieses Feld — dann stand nur `runner.model=<Blob>` da,
  und der Parser liess den Namen des **vorigen** Runners stehen. Die Spalte trug
  also nicht NULL, sondern einen falschen Namen (gemessen: die Zeile 11:06:37 des
  30.11. trug `gemma3:27b`, gelaufen ist `qwen3.5:27b`; ein phi3-Fehlschlag stand
  als `gemma2:2b`). Seit `tests/probe_logparser_modell.py` gilt:

  - Primärquelle sind die **Pro-Anfrage**-Zeilen `loading first model` und
    `evaluating already loaded` — 138 Stück gegen 139 Inferenz-GIN-Zeilen im
    Protokollauszug, und sie tragen den Blob auch bei `Load failed`.
  - Der Blob wird über den Manifest-Baum aufgelöst: `[ollama] models_dir` in
    `monitoring/config.toml`. Fehlt der Schlüssel, bleibt alles wie vorher — andere
    Hosts der Flotte sind unberührt.
  - **Nicht bestimmbar heisst NULL, nicht „wie vorher".** Ein geratener Name wäre
    eine zweite Wahrheit; eine Lücke ist eine fehlende Messung.
  - Grenze, die bleibt: zwei gleichzeitige Anfragen auf **verschiedene** Modelle
    sind aus dem Protokoll nicht trennbar — die GIN-Zeile nennt kein Modell.
  - **Alte Zeilen werden nicht korrigiert.** Der Blob steht in der DB nicht drin, die
    Information ist weg. Wer `ollama_requests` vor dem 30.11.2026 17:12 UTC nach
    Modell auswertet, rechnet auf teils falschen Etiketten; Dauer, Status, Zeit und
    Prompt-Tokens sind unberührt.

  Kontrollfall: `PROBE_OHNE_BLOB_AUFLOESUNG=1 python3 tests/probe_logparser_modell.py`
  schaltet die Auflösung ab, und dann **müssen** die 9 im Kopf der Probe genannten
  Fälle rot werden (gemessen 30.11.2026). Genau dieser Schalter hat einen stumpfen
  Testfall der Probe selbst aufgedeckt: Fall 11 war zunächst auch ohne Auflösung
  grün, weil Vorgänger-Name und erwartetes Modell dasselbe waren.
- **Process Logger**: liest `/proc/<host_pid>/{stat,status}` fuer ollama serve + runner alle 10s; berechnet CPU% als Delta ueber Intervall. Heartbeat-Write alle 60s auch ohne Delta. Negative CPU% (PID-reuse) werden auf 0 geclampt.

  **Die Rolle `runner` fehlte vom 05.11. bis zum 30.11.2026** (fA-2505): `system_metrics`
  trug nur noch `serve`, während die GPU mit 100 % rechnete — der Chart war voll, nichts
  wurde rot. Zwei unabhängige Gründe, beide behoben: es wurden nur die Kinder des
  **Haupt-Threads** gelesen (`/proc/<serve>/task/<serve>/children`), während Go den
  Unterprozess von einem beliebigen Thread aus startet (gemessen: task 2621, nicht 1960);
  und der `comm`-Filter verlangte `ollama`, während der Runner seit 0.40.6
  **`llama-server`** heißt. Gegenmessung 30.11.2026: alte Logik `[]`, neue Logik
  `[(21104, 'llama-server')]`. Die Auswahl steckt jetzt an genau **einer** Stelle
  (`get_runner_pids`), damit nicht zwei Filter auseinanderlaufen.

  Kontrollfall: `PROBE_OHNE_THREAD_SUCHE=1 python3 tests/probe_runner_pids.py` stellt die
  alte Suche her, und dann **müssen** die Fälle 2 und 5 rot werden. Der `comm`-Teil ist
  damit **nicht** gegengeprüft — er steckt in derselben Fassung; Fall 3 und 4 belegen ihn,
  der Schalter dreht ihn nicht um. Steht so im Kopf der Probe, damit niemand aus einem
  grünen Kontrollfall mehr schliesst als er trägt.

  Rückwirkend ist nichts zu heilen: die Zeilen aus diesen 25 Tagen fehlen. Wer
  `system_metrics` in dem Zeitraum nach der Last des Rechenprozesses auswertet, sieht nur
  `ollama serve` — den Verwalter, nicht den Rechner.
- **Stall Detector**: alle 5s; drei parallele Kriterien (strict/loose/ghost) — siehe REST-API-Section oben. Bei Open: gleichzeitig `mode` (A/B basierend auf MAX(util) der letzten 60s) und `client_ip` (most-recent /api/generate Request der letzten 5min) erfasst. Stack-Dump (Threads, /proc kernel-stacks via sudo, gdb backtrace) nach `monitoring/stalls/<ts>_pid<N>.txt`. Sudoers in `/etc/sudoers.d/ollama-monitor`. Bei Detector-Restart werden orphan-Events automatisch geschlossen.
- **Retention**: tiered — raw for 24 h, 5 s buckets for 7 days, 60 s buckets for 360 days.
  Run by `monitoring/retention.py` via the systemd timer `ollama-monitor-retention.timer`
  (daily 03:17). Sampled series are downsampled keeping **avg and max**; `ollama_requests`
  and `stall_events` are never downsampled, only deleted after 360 days.
  **The predecessor was a cron job that never ran once** — a multi-line command in
  `/etc/cron.d`, which the crontab format does not support. It went unnoticed for 146 days.
  Every run now writes to `maintenance_log`, and `tests/stack_check.py` fails if the last
  one is older than 25 h. Full rules in `monitoring/STANDARD.md`.
- **Container logs**: `json-file` does not rotate by default. Fleet standard is
  `max-size 25m` × `max-file 4` = 100 MB per container, set in both `/etc/docker/daemon.json`
  and `docker-compose.yml`. Takes effect only when a container is **recreated**.
  Beware: a NUL block from an unclean shutdown (2026-07-05 on ti-30 and ti11) makes
  `docker logs` stop dead at that offset while the file keeps growing — `--tail` still works,
  `--since` returns nothing. See `monitoring/STANDARD.md` §1a.
- **DB**: `monitoring/monitor.db` (SQLite WAL mode). Never compare timestamps against
  `datetime('now', …)` in SQL — the stored format uses `T`/`Z`, `datetime()` uses a space,
  and text comparison then makes every row of the current day "newer" than any cutoff of
  that day. Use `strftime('%Y-%m-%dT%H:%M:%SZ', 'now', …)`.
- **Dashboard**: Chart.js, wird bei jedem Seitenaufruf live aus SQLite generiert; rote Banderolen markieren Stall-Fenster auf GPU+CPU-Charts.
- **Portabilitaet**: `install.sh` ist idempotent + host-detecting (skipt Services wenn `nvidia-smi`/`docker` fehlen). Auf neuem Host: rsync + `config.toml` anpassen + `sudo ./install.sh`.

## Notes

- Comments in `docker-compose.yml` are bilingual (English + German).
- Image versions are pinned (not `:latest`) for controlled updates.
- The Open WebUI database (SQLite) lives at `openwebui/webui.db` under `$DATA_ROOT`.
- Vector DB data persists at `openwebui/vector_db/` under `$DATA_ROOT`.
- The monitoring stall detector requires a small NOPASSWD sudoers entry installed by `install.sh` — see README.md "Security model" for what it allows.
