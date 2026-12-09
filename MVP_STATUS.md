# KubeNivarak — Review & MVP Status

**Bottom line:** the boilerplate was a well-organised skeleton whose four milestone tests passed only because they mocked everything. It is now a working offline-first MVP: the full chain — detect a crashing pod, diagnose it, price the impact, queue an approval, approve it, open a GitOps PR, write an immutable audit trail — runs end to end with no cluster, no database and no API keys. The default suite still passes (13 tests), and the real Postgres/pgmq integration suite now passes live as well. What remains unproven is the non-database live path: real cluster telemetry, real Slack delivery and real GitHub credentials.

---

## 1. What the upload contained

635 lines of Python across `src/` and `tests/`, plus manifests, a compose file and a schema. The architecture was sound: a LangGraph supervisor routing between a DevOps ReAct specialist and a FinOps ReAct specialist, a `pgmq` queue as the human-approval inbox, an immutable `audit_logs` table, and a FastAPI Slack gateway that turns an approval into a pull request.

The problem was that almost nothing was connected. The tests asserted against mocks, so a green suite proved the mocks agreed with each other, not that the system ran.

## 2. Defects found

| # | Defect | Impact |
|:--|:-------|:-------|
| 1 | `mcp_client.py` called `get_tools(server_name=...)`, which the adapter does not accept | `TypeError` on startup; graph never built |
| 2 | No CrashLoopBackOff watcher existed — only an uncalled handler function | Milestone 3 outcome unreachable |
| 3 | No `/slack/events` endpoint and no signature verification, despite the README | Slack app could not be installed or verified |
| 4 | No OpenCost manifest | `OPENCOST_MCP_URL` could never resolve in-cluster |
| 5 | No offline path — needed cluster, Postgres and a paid key simultaneously | MVP could not be demonstrated or regression-tested |
| 6 | `requires-python >=3.12` | `pip install -e` refused on this machine |

## 3. What changed

| Area | Change |
|:-----|:-------|
| Providers | New `src/providers/` with cluster and cost protocols, a read-only Kubernetes/OpenCost implementation and a deterministic simulated one |
| MCP | Correct tool loading, graceful degradation to local tools when servers are unreachable |
| LLM | `src/llm.py` adds a deterministic offline chat model; the graph runs and quotes real tool figures with no key |
| Watcher | `src/workflows/watcher.py` polls for CrashLoopBackOff/OOMKilled/ImagePullBackOff with per-incident cooldown deduplication |
| Store | `src/store.py` splits audit store and proposal queue into Postgres and thread-safe memory backends, with automatic fallback |
| Slack | `/slack/events` with URL verification, HMAC-SHA256 signature checks on both endpoints, idempotent approvals |
| Manifests | `manifests/opencost.yaml` added; RBAC read-only guarantee untouched |
| Demo | `python -m src.demo` walks the whole flow and prints incident, cost, proposal, approval, PR and audit trail |
| Docs | README rewritten: offline demo first, then Postgres, then cluster, then Slack/GitHub, with an env-var table |

Python grew from 635 to 2,054 lines.

## 4. Proven versus unproven

| Claim | Status | Evidence |
|:------|:-------|:---------|
| All milestone tests pass | **Proven** | `13 passed in 1.17s` |
| Full flow runs offline end to end | **Proven** | `python -m src.demo` output |
| Watcher deduplicates one incident to one proposal | **Proven** | `test_m3_watcher_deduplicates...` |
| Bad Slack signature is rejected | **Proven** | `test_m4_rejects_bad_signature...` |
| Postgres + pgmq queue works live | **Proven** | 5 integration tests (`tests/integration/test_postgres_queue.py`) pass against PostgreSQL 17 on `127.0.0.1:55432` with live `pgvector` + `pgmq` |
| Real cluster read-only tools work | **Unproven** | No cluster or kubeconfig |
| Real Slack app installs and posts | **Unproven** | No bot token or signing secret |
| Real GitHub PR opens | **Unproven** | No token; PyGithub call mocked |

## 5. What remains before a production MVP

The offline MVP is complete, and the Postgres + pgmq queue path is now proven live. Remaining work is the non-database integration surface: point the provider at a `kind` cluster and confirm the read-only service account returns `no` for `delete pods`; install the Slack app against a public tunnel and click Approve for real; and open one real PR against a scratch GitOps repo. Each is a configuration exercise against code that already exists.

## 6. Suggested next sequence

Next sequence: add the cluster provider checks against `kind` with read-only RBAC verification and golden-file expectations on real `kubectl` output; wire the watcher to a live watch stream instead of polling; then install the Slack app and open the first real PR with live credentials. At that point all four original milestone outcomes are proven in a live stack.
