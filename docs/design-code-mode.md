# Design proposal: code mode alongside MCP tools

Status: **parked in backlog (2026-12-12).** HavCon stays on MCP tools; code mode is not planned until revisited. Nothing implemented. Open decisions are in section 9.

## 1. What Cloudflare's Code Mode is (verified from primary sources)

Sources: [Code Mode: the better way to use MCP](https://blog.cloudflare.com/code-mode/) (Sep 2025),
[Code Mode: give agents an entire API in 1,000 tokens](https://blog.cloudflare.com/code-mode-mcp/),
[How Code Mode works](https://developers.cloudflare.com/agents/tools/codemode/how-it-works/).

- Instead of exposing many tools to the model, the model gets **one tool that runs code**. The
  code calls a typed API generated from the tools' schemas, and results come back as logs/return value.
- Rationale given: models write more code than they emit tool calls, and chaining tool calls
  forces every intermediate result through the model.
- The code runs in a **V8 isolate** (Workers Dynamic Worker Loader), one fresh isolate per snippet.
  No filesystem, no env vars, outbound `fetch()`/`connect()` blocked by default (`globalOutbound: null`).
- Tools appear as **bindings**: calls cross the sandbox boundary by RPC to the host, which holds
  credentials and applies approval/logging policy. Generated code never sees credentials.
- Newer docs: a paused/resumable execution model. A call to an approval-required method aborts the
  pass; after approval the code is **re-run** and recorded calls are replayed. Docs list limits:
  experimental, replay requires deterministic code, rollback is compensation, not a transaction.
- The newer MCP variant exposes just `search()` and `execute()` and claims ~1,000 tokens for a
  2,500-endpoint API (their figure, tiktoken estimate).
- Not stated in the pages I read: execution timeouts. Cloudflare's gains are largest for huge APIs.

Takeaway for HavCon: the portable ideas are (1) one code-execution tool, (2) typed stubs, (3) sandbox
with no network and no credentials, (4) host-side broker that mediates every call. The V8-isolate
runtime itself is Cloudflare-specific and cannot be reused in a Kubernetes cluster.

## 2. What HavCon does today (read from `main`)

- `src/mcp_client.py` loads tools from the Kubernetes MCP server (`--read-only`) and OpenCost MCP
  via `langchain_mcp_adapters`; if a server is down it falls back to local tools
  (`src/providers/tools.py`, 10 `@tool` functions over `ClusterProvider`/`CostProvider`).
- `src/agents/supervisor.py` is a LangGraph router: supervisor -> `devops_agent` / `finops_agent`
  (`create_react_agent` with those tools) -> synthesize. In offline mode no LLM is used and
  `offline_devops_analysis` calls the tools in a fixed order.
- **Remediation is not LLM-generated.** `src/remediation.py` builds a deterministic change set from
  live cluster state. `src/policy.py` gates it (`HAVCON_PROD=1` -> human approval via Slack/PR; unset
  -> `src/autoheal.py` applies, rate-limited, never in protected namespaces).
- The tool surface is small: 6 cluster read tools, 4 cost read tools. All read-only.

## 3. What code mode would replace, and what it must not

**Replaces:** the LLM's tool-calling loop inside the two ReAct specialists, i.e. read-only
investigation (list pods, fetch logs/events, join with cost).

**Does not replace:** `remediation.py`, `policy.py`, `autoheal.py`, the pgmq proposal queue, Slack
approval, GitOps PR. Those stay deterministic and outside the sandbox.

Honest assessment: with 10 tools, Cloudflare's main win (not loading thousands of endpoint schemas)
does not apply. The real benefits here are (a) filtering/joining large outputs in code (all-namespace
pod lists, long logs) instead of pasting them into context, and (b) fewer LLM round trips. The risks
are extra moving parts and weaker reliability with small models (default is a Qwen flash model).
Code mode should therefore be opt-in-capable behind a flag and measured before becoming the default
(see section 8).

## 4. Architecture

```text
LangGraph devops/finops node
  mode=code: one tool `run_code(code)`  ──►  Broker (inside HavCon process)
  mode=mcp : existing ReAct + MCP tools       │  validates, enforces allowlist, timeouts, audit
                                              ▼
                                  Sandbox pod (per execution)  ──RPC──► Broker ──► existing tool list
```

Key rule to avoid reinventing: **the broker dispatches to the same tool objects HavCon already has**
(MCP tools, or the local provider fallback). Code mode is a layer over the existing tools, not a second
Kubernetes client. Typed stubs are generated from those tools' names, descriptions and JSON schemas
(`tool.args_schema`), so MCP and code mode cannot drift.

Language: Python (HavCon is Python; models write it well). Stubs example the model sees:

```python
# generated
def cluster_list_pods(namespace: str = "all") -> list[dict]: ...  # docstring from tool description
def cluster_get_pod_logs(namespace: str, pod_name: str, tail_lines: int = 50) -> str: ...
def cost_workload_monthly_cost(namespace: str, workload: str) -> dict: ...
```

Model returns e.g. a snippet that lists pods, picks those restarting, fetches the last 30 log lines
of each, and `print()`s a summary. Only the printed output (size-capped) returns to the model.

## 5. Sandbox choice and isolation

Options considered:

| Option | Isolation | Verdict |
|:--|:--|:--|
| In-process `exec` / RestrictedPython | none that is a security boundary | **Rejected.** |
| WASM Python (Pyodide) in a subprocess | decent, but heavy, and sandbox escape history is not mine to vouch for | Possible later |
| **Kubernetes Job/Pod per execution**, hardened | kernel namespaces + optional gVisor/Kata `runtimeClass` | **Proposed** |
| Cloudflare Dynamic Workers | strong, but not in-cluster and JS only | Out of scope (not Kubernetes native) |

Proposed sandbox pod, all enforced by manifests HavCon ships:

- Dedicated namespace `havcon-sandbox`; **no ServiceAccount token mounted**
  (`automountServiceAccountToken: false`), empty ServiceAccount with no RBAC.
- `NetworkPolicy`: default-deny ingress and egress; one egress rule to the broker Service port only
  (plus DNS if needed). No internet, no API server, no other pods.
- `securityContext`: non-root, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, drop ALL
  capabilities, `seccompProfile: RuntimeDefault`; Pod Security `restricted` on the namespace.
- No secrets, no env vars with credentials, no mounted volumes except an `emptyDir` (size-limited).
- Limits: `resources.limits` (e.g. 250m CPU / 128Mi), `activeDeadlineSeconds` (e.g. 30s), output cap
  (e.g. 16 KiB), max broker calls per execution (e.g. 50), `ttlSecondsAfterFinished` for cleanup.
- Optional `runtimeClassName: gvisor` (or kata) when the cluster has it. Without it the boundary is the
  container runtime only; this is called out below as a risk.
- Broker auth: a random per-execution token given to the pod; the broker accepts calls only for that
  execution, rejects after deadline, and **only for tools on the read-only allowlist**.
- The sandbox image is a minimal Python image with only the stub client (no `kubernetes` package, no
  `requests` needed beyond a tiny RPC helper). Generated code has no credentials to leak because none
  exist in the pod.

HavCon itself needs RBAC to create/delete Jobs in `havcon-sandbox` only (namespaced Role). This is a new
privilege and is the main reason code mode is opt-in.

## 6. Read-only vs write, and the approval policy

- **Code mode is read-only. Full stop.** The broker's allowlist is the 10 existing read tools. There is
  no write stub, so generated code cannot patch, delete, apply, or call the GitHub/Slack APIs, and the
  sandbox has no network or credentials to do it any other way.
- Mutations continue to flow only through: investigation -> `build_remediation` (deterministic) ->
  pgmq proposal -> `policy.auto_apply_allowed` / Slack approve -> GitOps PR or `autoheal`. `HAVCON_PROD=1`
  therefore behaves identically in both modes; code mode adds no new path to the cluster that skips it.
- Not adopting Cloudflare's pause/replay-on-approval model: it exists to let generated code perform
  approved writes. HavCon does not need generated writes, and replay semantics (determinism,
  divergence errors) are significant complexity for a CNCF-reviewed project.
- If LLM-authored remediation is ever wanted, it should emit a `Remediation` change set (data), not
  run code, and enter the same proposal path. Out of scope here.
- Audit: each execution writes an `audit_logs` row (code hash, broker calls, duration, outcome). The
  full code is stored so reviewers can see what the LLM ran.

## 7. Mode selection and fallback

`HAVCON_TOOL_MODE` = `auto` (default) | `code` | `mcp`.

- `mcp`: today's behavior, unchanged.
- `code`: code mode only; failure is reported, no fallback (for testing).
- `auto`: use code mode when all hold: sandbox namespace and Role present (a startup probe), broker
  reachable, a chat model that supports it is configured, and offline mode is off. Otherwise use MCP,
  and log the reason once.
- Per-step fallback in `auto`: a sandbox start failure, timeout, or a code error the model cannot fix
  after 1 retry makes that specialist step re-run through the existing MCP ReAct path. The fallback is
  recorded in the audit log.
- Offline/demo mode (no LLM) is untouched.

"If it's reinventing, use MCP": concretely, anything code mode would need beyond the existing 10 read tools
(a new Kubernetes API surface, writes, other servers) is **not** built; if the tool exists as MCP,
the MCP path serves it.

## 8. Smallest first slice

1. `src/codemode/stubs.py`: generate Python stubs text from the existing tool list. Unit test, no cluster.
2. `src/codemode/broker.py`: small HTTP endpoint dispatching allowlisted tool calls, with per-execution
   token, call/size/time limits. Unit tests with local provider tools.
3. `src/codemode/executor.py`: `Executor` protocol with one implementation creating the hardened Job;
   plus `manifests/base/sandbox/` (namespace, NetworkPolicy, Role, Job template).
4. `devops_agent` gets a `run_code` tool when mode resolves to code; `HAVCON_TOOL_MODE` + fallback.
5. Verification on kind: policy tests that the sandbox pod cannot reach the internet/API server/other
   pods (`kubectl exec`-style probe), a snippet that tries `import socket; connect()` fails, a
   `while True` is killed at the deadline, and a write attempt has no stub. Compare token use and
   latency vs MCP on the chaos scenarios (OOM/CrashLoop/ImagePull) before changing the default.

Finops agent and any extra tools come after the devops slice proves out.

## 9. Security concerns and decisions needed

Concerns, plainly:

1. **Generated code runs in a container, not a V8 isolate.** A container escape or a kernel bug is a
   larger risk than Cloudflare's model. Mitigate with gVisor/Kata where available; do not claim more
   than the cluster's runtime provides.
2. **Prompt injection reaches code**: pod logs and events are attacker-influenced text that the model
   reads, then it writes code. The allowlist (read-only, no network, no credentials) bounds the damage
   to data exposure through the output returned to the model. Output also flows to Slack, so
   the same redaction concerns as today apply.
3. **Broker is a new attack surface** inside the main HavCon process; keep it tiny, authenticated
   per execution, and not exposed outside the sandbox namespace.
4. **New RBAC**: HavCon gains Job create/delete in one namespace.
5. **Cost/latency**: pod start adds seconds per execution; Job churn on busy clusters.
6. **Weak benefit at 10 tools** (section 3); measure before defaulting.

Decisions needed:

- **D1 Language/sandbox:** Python in a hardened per-execution Job (recommended), or defer code mode until
  a lighter in-process sandbox (e.g. WASM) is vetted?
- **D2 Default:** ship with `auto` default as you said, or `mcp` default until the section 8 measurements
  show a win? (I recommend `mcp` default until measured, since your stated rule is "don't reinvent".)
- **D3 Scope of slice 1:** read-only devops investigation only (recommended), or include finops too?
- **D4 gVisor/Kata:** required when `HAVCON_PROD=1`, or best-effort?
- **D5 Is a new Role to create Jobs in `havcon-sandbox` acceptable** for the default manifests, or
  should it live in a separate optional overlay (recommended)?
