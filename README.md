# Havcon MVP — DevOps + FinOps (Offline-First)

Havcon is a human-in-the-loop DevOps/FinOps agent for Kubernetes.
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
- `HAVCON_STORE=postgres` (or `auto` to fallback to memory if unreachable)
- `DATABASE_URL=...`

## Proving the queue against real Postgres

No Docker daemon is required for this proof path.

```bash
export HAVCON_PG_PASSWORD="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 24)"
./scripts/setup_postgres.sh
```

```bash
./scripts/run_integration_tests.sh
```

## Optional real Kubernetes + OpenCost

```bash
kubectl apply -k manifests/overlays/dev
```

Set:
- `HAVCON_CLUSTER=kubernetes`
- `HAVCON_COST=opencost`
- `K8S_MCP_URL`, `OPENCOST_MCP_URL`, `OPENCOST_API_URL`

## Environments (Kustomize)

`manifests/base/` holds everything every environment shares. `manifests/overlays/<env>/` holds only
the differences. Nothing is duplicated between environments.

| Overlay | Cluster | Namespace | Watcher |
|:--|:--|:--|:--|
| `prod` | AWS account 1 | `havcon` | every 5 min |
| `staging` | AWS account 2 | `havcon` | every 10 min |
| `prod-dr` | GCP account | `havcon` | every 5 min |
| `dev` | dev cluster | `havcon` | every 30 min |

Render and apply:

```bash
kustomize build manifests/overlays/prod          # inspect what would be applied
kubectl apply -k manifests/overlays/prod         # apply it
kubectl diff -k manifests/overlays/prod          # preview the change
```

`kubectl apply -f manifests/` no longer works: the manifests live in `manifests/base/` and are only
complete once an overlay is applied on top. Use `-k` against an overlay.

Each overlay sets its own image tag, GitOps folder (`GITHUB_ENV_DIR`), Slack channel, watcher schedule and ingress host.
The namespace stays `havcon` everywhere because each environment is its own cluster.

## Deploy the gateway and watcher in-cluster

Build and push the image first, then apply an overlay:

```bash
docker build -t ghcr.io/santoshkatageri/havcon:0.1.0 .
docker push ghcr.io/santoshkatageri/havcon:0.1.0

kubectl apply -k manifests/overlays/prod
```

Create the credentials Secret out of band; `manifests/base/secret.example.yaml` is an empty template
and is not part of any overlay:

```bash
kubectl -n havcon create secret generic havcon-secrets \
  --from-literal=DATABASE_URL="postgresql://user:password@postgres:5432/havcon" \
  --from-literal=SLACK_BOT_TOKEN="<slack-bot-token>" \
  --from-literal=SLACK_SIGNING_SECRET="<slack-signing-secret>" \
  --from-literal=GITHUB_TOKEN="<github-token>" \
  --from-literal=LLM_API_KEY="<llm-api-key>"

# GITHUB_REPO and GITHUB_ENV_DIR are non-secret and come from each overlay ConfigMap.
```

What gets created:

| Object | Purpose |
|:--|:--|
| `ConfigMap/havcon-config` | Non-secret settings, `HAVCON_ALLOW_UNSIGNED=0` |
| `Deployment/havcon-gateway` | FastAPI on `:8000`, one replica, `/healthz` probes |
| `Service/havcon-gateway` | ClusterIP `:80` to the container's `http` port |
| `Ingress/havcon-gateway` | `/slack` and `/healthz` over TLS; host comes from the overlay |
| `CronJob/havcon-watcher` | `python -m src.workflows.watcher --once`, schedule from the overlay |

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
- Can only be bypassed if `SLACK_SIGNING_SECRET` is empty **and** `HAVCON_ALLOW_UNSIGNED=1`.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `LLM_API_KEY` | empty | Your API key. Bring your own: none is bundled |
| `LLM_BASE_URL` | empty | Base URL of your OpenAI-compatible endpoint |
| `LLM_MODEL` | empty | Model id as your endpoint names it |
| `HAVCON_CLUSTER` | `simulated` | `simulated` or `kubernetes` |
| `HAVCON_COST` | `simulated` | `simulated` or `opencost` |
| `HAVCON_STORE` | `auto` | `auto`, `postgres`, `memory` |
| `HAVCON_ALLOW_UNSIGNED` | `0` | Allow unsigned Slack requests only when secret empty |
| `WATCHER_COOLDOWN_SECONDS` | `900` | Incident dedup cooldown |
| `DATABASE_URL` | local postgres URL | Postgres connection string |
| `K8S_MCP_URL` | `http://localhost:8080/sse` | Kubernetes MCP URL |
| `OPENCOST_MCP_URL` | `http://localhost:9003/mcp` | OpenCost MCP URL |
| `OPENCOST_API_URL` | `http://localhost:9003` | OpenCost HTTP API base |
| `SLACK_BOT_TOKEN` | empty | Slack bot token |
| `SLACK_SIGNING_SECRET` | empty | Slack request verification secret |
| `SLACK_ALERT_CHANNEL` | `#havcon-alerts` | Default channel |
| `GITHUB_TOKEN` | empty | GitHub token for PR creation |
| `GITHUB_REPO` | empty | `org/repo` for GitOps PR |
| `GITHUB_BASE_BRANCH` | `main` | Base branch for PR |

## Bring your own LLM key

HavCon ships with no LLM provider, endpoint or key. Set `LLM_API_KEY`, `LLM_BASE_URL` and
`LLM_MODEL` to use any OpenAI-compatible endpoint. If any of the three is empty, HavCon runs on the
deterministic offline model and logs a warning naming what is missing.

## Crash watcher CLI

Run one poll pass:
```bash
python -m src.workflows.watcher --once
```

It prints detected incident(s), queued proposal id(s), and Slack blocks.


## Approval policy and self-heal

`HAVCON_PROD=1` requires a human approval for every fix; anything else, including the flag being
unset, applies fixes automatically (with an audit row, a per-workload rate limit and protected
namespaces). See [docs/self-heal.md](docs/self-heal.md) and the
[failure catalog](docs/failure-catalog.md).

## License

Apache License 2.0. See [LICENSE](LICENSE).
