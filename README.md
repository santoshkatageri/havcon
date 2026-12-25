# Havcon — Agentic Software Delivery Platform

Havcon is an open-source, closed-loop platform for building, deploying, and self-healing software. Git is the sole source of truth: every change, including automated remediation, lands as a reviewed PR.

1. **Autonomous Software Factory (`AGENTS.md`, `skills/`, `.github/workflows/`):** A 7-stage pipeline with 15 skills, from alignment docs to an adversarial pre-PR gate, so product repos ship small, verified vertical slices.
2. **Harness- & Model-Agnostic Ecosystem (`CLAUDE.md`, `GEMINI.md`, `ecosystem/`, `config/`):** The same `SKILL.md` workflows run in Claude Code, Codex CLI, Gemini CLI, and Cursor, with shared MCP server configs and a gateway that routes across Vertex AI Gemini, Anthropic, OpenAI, and local Ollama/vLLM.
3. **Self-Healing AI-Ready IDP (`src/`, `manifests/`, `blueprints/`):** A human-in-the-loop LangGraph supervisor for Kubernetes anomaly detection, remediation PRs, and cost right-sizing, plus golden-path blueprints for product repos.

### 7-Stage Pipeline

| Stage | Skills |
|---|---|
| 0: Align | `00-brownfield-recon`, `01-product-spec`, `02-architecture`, `03-program-design`, `04-vertical-slice` |
| 1: Isolate | `05-isolate-worktree` (Dedicated Worktree Map under `.havcon-worktrees/<repo>/`) |
| 2: Build | `06-build-service` |
| 3: Prove | `07-prove-evidence` |
| 4: Enforce (RTIE) | `08-red-team-integrity` (cross-harness, SHA-pinned verdict) |
| 5: Ship | `09-ship-pr` |
| 6: Operate | `10-incident-triage`, `11-self-heal-pr`, `12-finops-rightsize` |
| 7: Learn & Evolve | `13-token-hygiene` (all stages), `14-rl-feedback-loop` |

---

## Architecture & Repository Layout

```text
havcon/
├── AGENTS.md                        # 7-stage pipeline and GitOps rules
├── CLAUDE.md / GEMINI.md            # Harness entrypoints pointing to @AGENTS.md
├── skills/                          # 15 SKILL.md workflows (00–14) across the 7 stages
├── ecosystem/                       # Example MCP server and Headroom gateway configs
├── blueprints/                      # Standalone product starters (FastAPI + React + pgmq + Caddy + KMS)
├── .github/workflows/               # Reusable CI verification gates for external product repos
├── src/                             # LangGraph supervisor/specialists, watcher, Slack webhook, GitOps PRs
├── config/                          # Model-agnostic LLM provider profile templates
├── manifests/                       # Kustomize base + overlays (prod, staging, prod-dr, dev)
├── scripts/ & sql/                  # Postgres 17 + pgvector + pgmq setup & product installer scripts
└── tests/                           # Deterministic offline & Postgres integration test suite
```

---

## Part 1: Using Havcon as a Software Factory (For Product Repos)

Keep product application code (such as `aeosight`) in its own repository. The installer symlinks all 15 skills and writes a product-scoped `AGENTS.md` template if none exists:

```bash
./scripts/install-havcon-into-product.sh /path/to/your-product-repo
```

External repositories can also call Havcon's reusable CI workflow on every PR:

```yaml
jobs:
  factory-gate:
    uses: santoshkatageri/havcon/.github/workflows/factory-python-react.yml@<commit-sha>  # pin; never @main
```

Copy `ecosystem/mcp-servers/mcp.example.json` and `ecosystem/gateway/headroom.example.yaml` into the product repo and pin every version placeholder.

Starter application templates live under `blueprints/` (including `blueprints/fastapi-react-pgmq-compose/` for single-VM pilot deployments with Caddy, FastAPI, PostgreSQL `pgmq`, and GCP KMS envelope encryption).

---

## Part 2: Agentic DevOps, Self-Heal & FinOps Runtime

Havcon runs in two modes:
* **Simulated (default):** Fully offline, deterministic, no cluster, no Postgres, and no API key required.
* **Real backends:** Kubernetes API/MCP, OpenCost API/MCP, PostgreSQL (`pgmq` + `pgvector`), Slack, and GitHub.

### Simulated vs. Real Backends

* **Cluster Data:** Uses a fixed realistic fixture set by default, or switches to a read-only Kubernetes API/MCP client.
* **Cost Data:** Derives monthly estimates (`hourly × 730`) from simulated cluster metrics by default, or connects to OpenCost API/MCP.
* **LLM Engine:** Runs a deterministic offline model by default, or loads named OpenAI-compatible / Anthropic profiles.
* **State & Queue:** Uses an in-process memory store by default, or PostgreSQL (`pgmq` queue + audit table).
* **Slack & GitHub:** Logs replies locally and mocks PR URLs in offline mode, or uses Slack SDK and PyGithub in live mode.

### Quickstart (Offline Demo First)

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python -m src.demo
pytest -v
```

The demo runs: watcher detect → proposal queued → approval action → PR URL (mocked) → audit trail.

### Crash Watcher CLI

Run one poll pass:

```bash
python -m src.workflows.watcher --once
```

It prints detected incident(s), queued proposal ID(s), and Slack blocks.

### Approval Policy and Self-Heal

* The watcher is propose-only in every mode, whatever `HAVCON_PROD` is set to: it queues each fix as a proposal with an audit row, a human Approve opens a GitOps PR, and the change reaches the cluster only after that PR is reviewed, merged and reconciled. Protected namespaces and the per-workload cooldown limit what it proposes. See [docs/self-heal.md](docs/self-heal.md) and the [failure catalog](docs/failure-catalog.md), which also records what a single historical live-LLM run (2026-12-12) verified and the limits seen then (latency, report text).
* Namespaced tool calls are limited to the watched namespaces (`HAVCON_WATCH_NAMESPACES`; empty = every namespace except the protected ones), because tool output is sent to the configured LLM provider. Filtering of cluster-wide pod/deployment/HPA listings applies only to the built-in fallback providers; loaded MCP tools are guarded when their schema declares a `namespace`, and MCP tools without one pass through, so their cluster-level exposure depends on the tool. Cluster-wide node inventory and node cost tools are not namespace-scoped and, when enabled, can still send cluster-level data to that provider.

---

## Optional Real Postgres (`pgmq` + `pgvector`)

You can run Postgres 17 + `pgvector` + `pgmq` directly on your machine without Docker:

```bash
export HAVCON_PG_PASSWORD="\$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 24)"
./scripts/setup_postgres.sh
./scripts/run_integration_tests.sh
```

Set `HAVCON_STORE=postgres` (or `auto` to fall back to memory if unreachable) and `DATABASE_URL=...`.

---

## Kubernetes & Kustomize Overlays

`manifests/base/` holds shared resources while `manifests/overlays/<env>/` holds environment-specific differences across four target clusters (`prod` on AWS account 1 every 5 min, `staging` on AWS account 2 every 10 min, `prod-dr` on GCP every 5 min, and `dev` every 30 min):

```bash
kustomize build manifests/overlays/prod   # inspect rendered manifests
kubectl apply -k manifests/overlays/prod  # apply overlay
kubectl diff -k manifests/overlays/prod   # preview changes
```

*(Note: `kubectl apply -f manifests/` is unsupported; always apply with `-k` against an overlay.)*

### Deploy Gateway and Watcher In-Cluster

Build or pull the container image (`ghcr.io/santoshkatageri/havcon`), create `havcon-secrets` out of band (`DATABASE_URL`, `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`, `GITHUB_TOKEN`), and apply an overlay:

```bash
docker build -t ghcr.io/santoshkatageri/havcon:0.1.0 .
docker push ghcr.io/santoshkatageri/havcon:0.1.0
kubectl apply -k manifests/overlays/prod
```

This deploys `ConfigMap/havcon-config`, `Deployment/havcon-gateway` (FastAPI on `:8000` with `/healthz` probes), `Service/havcon-gateway`, `Ingress/havcon-gateway` (TLS routing `/slack` and `/healthz`), and `CronJob/havcon-watcher`.

### Slack & GitHub Webhook Wiring

Start the webhook API locally:

```bash
uvicorn src.api.slack_webhook:app --host 0.0.0.0 --port 8000
```

* Endpoints: `GET /healthz`, `POST /slack/events`, `POST /slack/actions`.
* Signature verification is enforced whenever `SLACK_SIGNING_SECRET` is set, and can only be bypassed if `SLACK_SIGNING_SECRET` is empty **and** `HAVCON_ALLOW_UNSIGNED=1`.

---

## LLM Providers (Model-Agnostic Routing)

Havcon ships with no embedded model, endpoint, or API key—defaulting to the deterministic offline model when unconfigured.

1. Copy `config/llm-providers.example.yaml` and define named profiles (`type`: `openai-compatible` or `anthropic`, `model`, `base_url`, and `api_key_env`; omit `api_key_env` for keyless local endpoints such as Ollama).
2. Set `LLM_PROVIDERS_FILE` and `LLM_PROVIDER` (or supply `LLM_API_KEY`, `LLM_BASE_URL`, and `LLM_MODEL` for a single legacy OpenAI-compatible endpoint).
3. For `type: anthropic`, install `pip install 'havcon-mvp[anthropic]'`.

In Kubernetes, mount the provider config and keys as `ConfigMap/havcon-llm-providers` and `Secret/havcon-llm-keys`.

---

## Key Environment Variables

* **LLM Routing:** `LLM_PROVIDER`, `LLM_PROVIDERS_FILE`, `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`
* **Backends & Store:** `HAVCON_CLUSTER` (`simulated` | `kubernetes`), `HAVCON_COST` (`simulated` | `opencost`), `HAVCON_STORE` (`auto` | `postgres` | `memory`), `DATABASE_URL`
* **MCP Endpoints:** `K8S_MCP_URL` (`http://localhost:8080/sse`), `OPENCOST_MCP_URL` (`http://localhost:9003/mcp`), `OPENCOST_API_URL` (`http://localhost:9003`)
* **Watcher & Safety:** `HAVCON_PROD` (`1` = require human approval), `WATCHER_COOLDOWN_SECONDS` (`900`), `HAVCON_ALLOW_UNSIGNED` (`0`)
* **Slack & GitHub:** `SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET`, `SLACK_ALERT_CHANNEL` (`#havcon-alerts`), `GITHUB_TOKEN`, `GITHUB_REPO`, `GITHUB_BASE_BRANCH` (`main`), `GITHUB_ENV_DIR`

---

## License

Apache License 2.0. See [LICENSE](LICENSE).
