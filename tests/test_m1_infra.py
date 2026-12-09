from pathlib import Path

import yaml


def test_m1_readonly_rbac_has_zero_write_verbs():
    rbac_path = Path("manifests/base/rbac-readonly.yaml")
    docs = list(yaml.safe_load_all(rbac_path.read_text()))
    cluster_role = next(d for d in docs if d["kind"] == "ClusterRole")

    forbidden_verbs = {"create", "update", "patch", "delete", "deletecollection"}
    for rule in cluster_role["rules"]:
        verbs = set(rule["verbs"])
        assert verbs.isdisjoint(forbidden_verbs), f"Write verbs detected in RBAC: {verbs}"
        assert verbs == {"get", "list", "watch"}


def test_m1_sql_schema_defines_pgmq_and_audit_logs():
    sql_text = Path("sql/01_init_schema.sql").read_text()
    assert "CREATE EXTENSION IF NOT EXISTS pgmq;" in sql_text
    assert "CREATE EXTENSION IF NOT EXISTS vector;" in sql_text
    assert "pgmq.create('remediation_approvals')" in sql_text
    assert "CREATE TABLE IF NOT EXISTS audit_logs" in sql_text


def test_m1_opencost_manifest_exists_and_uses_kubenivarak_namespace():
    doc_text = Path("manifests/base/opencost.yaml").read_text()
    docs = list(yaml.safe_load_all(doc_text))
    dep = next(d for d in docs if d["kind"] == "Deployment")
    svc = next(d for d in docs if d["kind"] == "Service")
    assert dep["metadata"]["namespace"] == "kubenivarak"
    assert svc["metadata"]["namespace"] == "kubenivarak"
    assert dep["spec"]["template"]["spec"]["serviceAccountName"] == "kubenivarak-agent"
