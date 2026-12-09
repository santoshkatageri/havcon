# KubeNivarak MVP — DevOps + FinOps (Offline-First)

KubeNivarak is a human-in-the-loop DevOps/FinOps agent for Kubernetes.
It keeps the LangGraph supervisor/specialist architecture and can run in two modes:

- **Simulated (default):** fully offline, deterministic, no cluster, no Postgres, no OpenAI key required.
- **Real backends:** Kubernetes API, OpenCost API/MCP, PostgreSQL (`pgmq` + `pgvector`), Slack, GitHub.

## What is simulated vs real

| Component | Simulated default | Real backend option |
|---|---|---|
| Cluster data | Fixed realistic fixture set | Kubernetes read-only API client |
| Cost data | Derived from simulated cluster (hourly×730=monthly) | OpenCost API/MCP |
| LLM | Deterministic offline model | ChatOpenAI |
| Store | In-process memory audit+queue | PostgreSQL (`pgmq` queue + audit table) |
| Slack replies | Logged locally when no bot token | `chat.postMessage` via Slack SDK |
| GitHub PR | Mockable in tests/demo | Real PR via PyGithub |

## Quickstart (offline demo first)

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python -m src.demo
pytest -v
```

The demo runs: watcher detect → proposal queued → approval action → PR URL (mocked) → audit trail.

## Optional real Postgres

You can run Postgres 17 + pgvector + pgmq directly on this machine (no Docker required).

Set:
- `KUBENIVARAK_STORE=postgres` (or `auto` to fallback to memory if unreachable)
- `DATABASE_URL=...`

## Proving the queue against real Postgres

No Docker daemon is required for this proof path.

```bash
export KUBENIVARAK_PG_PASSWORD="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 24)"
./scripts/setup_postgres.sh
```

```bash
./scripts/run_integration_tests.sh
```

## Optional real Kubernetes + OpenCost

```bash
kubectl apply -k manifests/overlays/dev-kubekloud
```

Set:
- `KUBENIVARAK_CLUSTER=kubernetes`
- `KUBENIVARAK_COST=opencost`
- `K8S_MCP_URL`, `OPENCOST_MCP_URL`, `OPENCOST_API_URL`

## Environments (Kustomize)

`manifests/base/` holds everything every environment shares. `manifests/overlays/<env>/` holds only
the differences. Nothing is duplicated between environments.

| Overlay | Cluster | Namespace | Watcher |
|:--|:--|:--|:--|
| `prod-aws` | AWS account 1 | `kubenivarak` | every 5 min |
| `staging-aws` | AWS account 2 | `kubenivarak` | every 10 min |
| `prod-gcp` | GCP account | `kubenivarak` | every 5 min |
| `dev-kubekloud` | KubeKloud dev | `kubenivarak` | every 30 min |

Render and apply:

```bash
kustomize build manifests/overlays/prod-aws          # inspect what would be applied
kubectl apply -k manifests/overlays/prod-aws         # apply it
kubectl diff -k manifests/overlays/prod-aws          # preview the change
```

`kubectl apply -f manifests/` no longer works: the manifests live in `manifests/base/` and are only
complete once an overlay is applied on top. Use `-k` against an overlay.

Each overlay sets its own image tag, GitOps folder (`GITHUB_ENV_DIR`), Slack channel, watcher schedule and ingress host.
The namespace stays `kubenivarak` everywhere because each environment is its own cluster.

## Deploy the gateway and watcher in-cluster

Build and push the image first, then apply an overlay:

```bash
docker build -t ghcr.io/santoshkatageri/kubenivarak:0.1.0 .
docker push ghcr.io/santoshkatageri/kubenivarak:0.1.0

kubectl apply -k manifests/overlays/prod-aws
```

Create the credentials Secret out of band; `manifests/base/secret.example.yaml` is an empty template
and is not part of any overlay:

```bash
kubectl -n kubenivarak create secret generic kubenivarak-secrets \
  --from-literal=DATABASE_URL="postgresql://user:password@postgres:5432/kubenivarak" \
  --from-literal=SLACK_BOT_TOKEN="<slack-bot-token>" \
  --from-literal=SLACK_SIGNING_SECRET="<slack-signing-secret>" \
  --from-literal=GITHUB_TOKEN="<github-token>" \
  --from-literal=OPENAI_API_KEY="<openai-key>"

# GITHUB_REPO and GITHUB_ENV_DIR are non-secret and come from each overlay ConfigMap.
```

What gets created:

| Object | Purpose |
|:--|:--|
| `ConfigMap/kubenivarak-config` | Non-secret settings, `KUBENIVARAK_ALLOW_UNSIGNED=0` |
| `Deployment/kubenivarak-gateway` | FastAPI on `:8000`, one replica, `/healthz` probes |
| `Service/kubenivarak-gateway` | ClusterIP `:80` to the container's `http` port |
| `Ingress/kubenivarak-gateway` | `/slack` and `/healthz` over TLS; host comes from the overlay |
| `CronJob/kubenivarak-watcher` | `python -m src.workflows.watcher --once`, schedule from the overlay |

Point Slack's Event Subscriptions at `https://<overlay-host>/slack/events` and Interactivity at
`https://<overlay-host>/slack/actions` once the ingress has a certificate.

## Optional Slack + GitHub wiring

- `SLACK_SIGNING_SECRET`, `SLACK_BOT_TOKEN`
- `GITHUB_TOKEN`, `GITHUB_REPO`, `GITHUB_BASE_BRANCH`, `GITHUB_ENV_DIR`

Start API:
```bash
uvicorn src.api.slack_webhook:app --host 0.0.0.0 --port 8000
```

Endpoints:
- `GET /healthz`
- `POST /slack/events`
- `POST /slack/actions`

Signature verification rules:
- Enforced whenever `SLACK_SIGNING_SECRET` is set.
- Can only be bypassed if `SLACK_SIGNING_SECRET` is empty **and** `KUBENIVARAK_ALLOW_UNSIGNED=1`.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `OPENAI_API_KEY` | empty | If set, uses ChatOpenAI; else offline model |
| `OPENAI_MODEL` | `gpt-4o` | OpenAI model name |
| `KUBENIVARAK_CLUSTER` | `simulated` | `simulated` or `kubernetes` |
| `KUBENIVARAK_COST` | `simulated` | `simulated` or `opencost` |
| `KUBENIVARAK_STORE` | `auto` | `auto`, `postgres`, `memory` |
| `KUBENIVARAK_ALLOW_UNSIGNED` | `0` | Allow unsigned Slack requests only when secret empty |
| `WATCHER_COOLDOWN_SECONDS` | `900` | Incident dedup cooldown |
| `DATABASE_URL` | local postgres URL | Postgres connection string |
| `K8S_MCP_URL` | `http://localhost:8080/sse` | Kubernetes MCP URL |
| `OPENCOST_MCP_URL` | `http://localhost:9003/mcp` | OpenCost MCP URL |
| `OPENCOST_API_URL` | `http://localhost:9003` | OpenCost HTTP API base |
| `SLACK_BOT_TOKEN` | empty | Slack bot token |
| `SLACK_SIGNING_SECRET` | empty | Slack request verification secret |
| `SLACK_ALERT_CHANNEL` | `#kubenivarak-alerts` | Default channel |
| `GITHUB_TOKEN` | empty | GitHub token for PR creation |
| `GITHUB_REPO` | empty | `org/repo` for GitOps PR |
| `GITHUB_BASE_BRANCH` | `main` | Base branch for PR |

## Crash watcher CLI

Run one poll pass:
```bash
python -m src.workflows.watcher --once
```

It prints detected incident(s), queued proposal id(s), and Slack blocks.
