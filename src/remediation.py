"""Turn an incident into a concrete, reviewable fix.

A fix is a *container change set* for one Deployment container, e.g.
``{"resources": {"limits": {"memory": "1Gi"}}}`` or, for a bad rollout,
``{"image": "app:1.0", "command": None}`` (None removes the key). The same change
set drives three consumers: the Slack message (human-readable YAML), the GitOps
PR (merged into the manifest with comments preserved) and the optional direct
apply used by the non-prod auto-heal policy.
"""
from __future__ import annotations

import copy
import difflib
import io
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any

from ruamel.yaml import YAML

from src.config import settings
from src.diagnosis import classify_logs


@dataclass
class Remediation:
    kind: str  # "resources" | "rollback" | "manual"
    summary: str
    cause: str = ""
    container: str = ""
    changes: dict[str, Any] = field(default_factory=dict)
    monthly_cost_delta_usd: float = 0.0  # positive = costs more

    @property
    def actionable(self) -> bool:
        return self.kind != "manual" and bool(self.changes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "summary": self.summary,
            "cause": self.cause,
            "container": self.container,
            "changes": self.changes,
            "monthly_cost_delta_usd": round(self.monthly_cost_delta_usd, 2),
        }


ROLLBACK_KEYS = ("image", "command", "args", "env", "envFrom")

# Bump when planning logic changes, so outcome records can be compared per remediator version.
REMEDIATOR_VERSION = "1"


# ---------------------------------------------------------------- quantities
def parse_mem_mib(value: str | None) -> int:
    if not value:
        return 0
    v = str(value).strip()
    units = {"Ki": 1 / 1024, "Mi": 1, "Gi": 1024, "Ti": 1024 * 1024, "K": 1000 / 1048576, "M": 1000000 / 1048576, "G": 1e9 / 1048576}
    for suffix, mult in units.items():
        if v.endswith(suffix):
            return int(math.ceil(float(v[: -len(suffix)]) * mult))
    return int(math.ceil(float(v) / 1048576))


def fmt_mem(mib: int) -> str:
    return f"{mib // 1024}Gi" if mib % 1024 == 0 else f"{mib}Mi"


def parse_cpu_m(value: str | None) -> int:
    if not value:
        return 0
    v = str(value)
    return int(float(v[:-1])) if v.endswith("m") else int(float(v) * 1000)


def _round_up(n: int, step: int) -> int:
    return int(math.ceil(n / step) * step)


# ------------------------------------------------------------------- planning
def build_remediation(incident, cluster, logs: str = "") -> Remediation:
    """Plan a fix for ``incident`` from live cluster state (never from constants)."""
    containers = cluster.get_deployment_containers(incident.namespace, incident.workload)
    if containers is None:
        return Remediation("manual", f"{incident.workload} is not a Deployment I can patch; investigate manually.")
    target = next((c for c in containers if c["name"] == incident.container), containers[0])
    name = target["name"]

    if incident.reason == "OOMKilled":
        return _plan_oom(incident, target, name)
    if incident.reason == "Unschedulable":
        return _plan_unschedulable(incident, cluster, target, name)
    if incident.reason in {"CrashLoopBackOff", "ImagePullBackOff", "CreateContainerConfigError"}:
        return _plan_rollback(incident, cluster, target, name, logs)
    return Remediation(
        "manual",
        f"{incident.reason} on {incident.workload} needs a human: no safe automatic change is known.",
        cause=incident.reason,
        container=name,
    )


def _plan_oom(incident, target: dict, name: str) -> Remediation:
    limits = (target.get("resources") or {}).get("limits") or {}
    current = parse_mem_mib(limits.get("memory"))
    if current <= 0:
        return Remediation("manual", "OOMKilled but the container has no memory limit; the node is out of memory.", "node_memory_pressure", name)
    new = _round_up(max(current * 2, current + 256), 64)
    new = min(new, settings.havcon_max_memory_limit_mib)
    if new <= current:
        return Remediation(
            "manual",
            f"OOMKilled at {fmt_mem(current)} and the safety cap ({fmt_mem(settings.havcon_max_memory_limit_mib)}) is reached; "
            "the application likely leaks memory and needs a code fix.",
            "oom_at_cap",
            name,
        )
    changes: dict[str, Any] = {"resources": {"limits": {"memory": fmt_mem(new)}}}
    req = parse_mem_mib(((target.get("resources") or {}).get("requests") or {}).get("memory"))
    if req > new:
        changes["resources"]["requests"] = {"memory": fmt_mem(new)}
    delta = (new - current) / 1024 * settings.havcon_memory_usd_per_gib_month
    return Remediation(
        "resources",
        f"Raise memory limit {fmt_mem(current)} -> {fmt_mem(new)} for container '{name}' (it was OOMKilled at {fmt_mem(current)}).",
        "memory_limit_too_low",
        name,
        changes,
        delta,
    )


def _plan_unschedulable(incident, cluster, target: dict, name: str) -> Remediation:
    events = [e for e in cluster.list_namespace_events(incident.namespace) if e.reason == "FailedScheduling" and (not e.object_name or e.object_name == incident.pod_name)]
    text = " ".join(e.message for e in events)
    nodes = cluster.list_nodes()
    resources = target.get("resources") or {}
    requests = resources.get("requests") or {}
    changes: dict[str, Any] = {}
    notes = []
    if "Insufficient memory" in text and nodes:
        cap = max(n.allocatable_memory_mib for n in nodes)
        want = parse_mem_mib(requests.get("memory"))
        new = min(want, max(64, cap // 4 // 64 * 64))
        if new < want:
            changes.setdefault("resources", {}).setdefault("requests", {})["memory"] = fmt_mem(new)
            notes.append(f"memory request {fmt_mem(want)} -> {fmt_mem(new)}")
    if "Insufficient cpu" in text and nodes:
        cap = max(n.allocatable_cpu_millicores for n in nodes)
        want = parse_cpu_m(requests.get("cpu"))
        new = min(want, max(50, cap // 4))
        if new < want:
            changes.setdefault("resources", {}).setdefault("requests", {})["cpu"] = f"{new}m"
            notes.append(f"cpu request {want}m -> {new}m")
    if not changes:
        return Remediation("manual", "Pod is Unschedulable for a reason other than excessive CPU/memory requests.", "unschedulable_other", name)
    # Keep limits >= requests so the change set stays valid.
    return Remediation("resources", f"Lower requests so the pod fits a node: {', '.join(notes)}.", "requests_exceed_node_capacity", name, changes)


def _plan_rollback(incident, cluster, target: dict, name: str, logs: str) -> Remediation:
    cause = {"ImagePullBackOff": "bad_image", "CreateContainerConfigError": "bad_container_config"}.get(incident.reason) or classify_logs(logs)[0]
    revisions = cluster.list_revisions(incident.namespace, incident.workload)
    manual = lambda why: Remediation("manual", f"{incident.reason} ({cause}): {why}", cause, name)  # noqa: E731
    if len(revisions) < 2:
        return manual("there is no earlier revision to roll back to; fix the configuration or image manually.")

    # Only a failure that starts right after a rollout is attributed to it. A crash loop in a
    # long-running revision (dependency outage, bad data) is not fixed by rolling back.
    current, previous = revisions[0], revisions[1]
    age = time.time() - (current.get("created") or 0)
    if not current.get("created") or age > settings.havcon_rollback_window_minutes * 60:
        return manual(
            f"the current revision was not rolled out in the last {settings.havcon_rollback_window_minutes} minutes, "
            "so the failure is not attributed to a release; a rollback is not proposed."
        )

    # Only the immediately previous revision: it is the one this rollout replaced. Older
    # revisions are not known to have worked, and may be revisions that were already rolled back from.
    old = next((c for c in previous["containers"] if c["name"] == name), None)
    changes = {k: old.get(k) for k in ROLLBACK_KEYS if old and old.get(k) != target.get(k)}  # None deletes the key
    if not changes:
        return manual("the previous revision has the same spec; fix the configuration or image manually.")
    return Remediation(
        "rollback",
        f"Roll container '{name}' back to revision {previous['revision']} ({', '.join(sorted(changes))} differ from the failing rollout).",
        cause,
        name,
        changes,
    )


# ------------------------------------------------------------- change sets
def apply_container_changes(container: dict, changes: dict) -> dict:
    out = copy.deepcopy(container)
    for key, value in changes.items():
        if value is None:
            out.pop(key, None)
        elif isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _deep_merge(base: dict, extra: dict) -> dict:
    merged = copy.deepcopy(base)
    for k, v in extra.items():
        if v is None:  # None removes the key at any depth, as in _merge_into
            merged.pop(k, None)
        elif isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def inverse_changes(before: dict, changes: dict) -> dict:
    """The change set that undoes ``changes`` on a container that looked like ``before``:
    ``apply_container_changes(apply_container_changes(before, changes), inverse) == before``.
    Keys that did not exist before map to None (removed)."""
    inverse: dict[str, Any] = {}
    for key, value in changes.items():
        old = before.get(key)
        if isinstance(value, dict) and isinstance(old, dict):
            inverse[key] = inverse_changes(old, value)
        else:
            inverse[key] = copy.deepcopy(old)  # None when absent: removes the key
    return inverse


def changes_as_yaml(changes: dict) -> str:
    y = YAML()
    y.default_flow_style = False
    buf = io.StringIO()
    y.dump(changes, buf)
    return buf.getvalue()


def _to_plain(node):
    if isinstance(node, dict):
        return {k: _to_plain(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_to_plain(v) for v in node]
    return node


def _round_trip_yaml(text: str) -> YAML:
    """A round-trip YAML that re-emits the file's own list indentation, so a PR diff
    shows only the lines that changed."""
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    lines = text.splitlines()
    for prev, cur in zip(lines, lines[1:]):
        dash = re.match(r"^(\s*)-\s", cur)
        if dash and prev.rstrip().endswith(":") and not prev.lstrip().startswith("-"):
            offset = len(dash.group(1)) - (len(prev) - len(prev.lstrip()))
            y.indent(mapping=2, sequence=offset + 2, offset=offset)
            break
    return y


def merge_changes_into_manifest(text: str, workload: str, container: str, changes: dict) -> str:
    """Round-trip edit of a (multi-document) manifest: comments/ordering survive and
    no key is ever duplicated."""
    y = _round_trip_yaml(text)
    docs = list(y.load_all(text))
    matched = False
    for doc in docs:
        if not isinstance(doc, dict) or doc.get("kind") != "Deployment":
            continue
        if (doc.get("metadata") or {}).get("name") != workload:
            continue
        for c in doc["spec"]["template"]["spec"]["containers"]:
            if c.get("name") == container:
                _merge_into(c, changes)
                matched = True
    if not matched:
        raise ValueError(f"Deployment {workload} container {container} not found in manifest")
    buf = io.StringIO()
    y.dump_all(docs, buf)
    return buf.getvalue()


def _merge_into(node, changes: dict) -> None:
    for key, value in changes.items():
        if value is None:
            node.pop(key, None)
        elif isinstance(value, dict) and isinstance(node.get(key), dict):
            _merge_into(node[key], value)
        else:
            node[key] = value


def unified_diff(before: str, after: str, path: str) -> str:
    return "".join(
        difflib.unified_diff(before.splitlines(True), after.splitlines(True), f"a/{path}", f"b/{path}")
    )


_SAFE_PATH = re.compile(r"^[A-Za-z0-9_./-]+$")


def manifest_path(namespace: str, workload: str) -> str:
    path = settings.github_manifest_path.format(namespace=namespace, workload=workload)
    if settings.github_env_dir:
        path = f"{settings.github_env_dir.strip('/')}/{path}"
    if path.startswith("/") or ".." in path.split("/") or not _SAFE_PATH.match(path):
        raise ValueError(f"Unsafe manifest path: {path}")
    return path
