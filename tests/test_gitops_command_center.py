"""Offline tests for the worktree map, the static RTIE scan, the SHA-pinned ship gate, and the CLI."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from factory import cli
from factory.rtie import (
    IntegrityGateError,
    assert_ship_allowed,
    head_sha,
    parse_unified_diff,
    scan_diff,
    write_verdict,
)
from factory.worktree_map import (
    OwnershipConflictError,
    ProtectedPathError,
    SliceRecord,
    WorkspaceSpec,
    WorktreeMap,
    WorktreeMapError,
)

SHA_A = "a" * 40
SHA_B = "b" * 40


def make_diff(path: str, *added: str, removed: tuple[str, ...] = ()) -> str:
    body = [f"-{line}" for line in removed] + [f"+{line}" for line in added]
    return "\n".join(
        [
            f"diff --git a/{path} b/{path}",
            f"--- a/{path}",
            f"+++ b/{path}",
            f"@@ -1,{len(removed)} +1,{len(added)} @@",
            *body,
        ]
    ) + "\n"


def record(slice_id: str, *owned: str, harness: str = "claude-code") -> SliceRecord:
    return SliceRecord(
        slice_id=slice_id,
        branch=f"feat/{slice_id}",
        path=f"/wt/{slice_id}",
        builder_harness=harness,
        owned_paths=list(owned),
    )


@pytest.fixture
def wm(tmp_path: Path) -> WorktreeMap:
    return WorktreeMap(WorkspaceSpec(repo="demo", base_dir=tmp_path))


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "demo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    git(root, "config", "commit.gpgsign", "false")
    (root / "README.md").write_text("demo\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "init")
    return root


# (a) owned_paths partitioning


def test_overlapping_owned_paths_are_blocked(wm: WorktreeMap) -> None:
    wm.claim(record("billing", "src/services/billing"))
    with pytest.raises(OwnershipConflictError, match="billing"):
        wm.claim(record("invoices", "src/services/billing/invoices.py"))
    with pytest.raises(OwnershipConflictError):
        wm.claim(record("services", "src/services"))
    wm.claim(record("billing-ui", "src/services/billing_ui"))  # sibling prefix, not a parent
    assert sorted(wm.read().slices) == ["billing", "billing-ui"]


def test_rejected_claim_leaves_registry_unchanged(wm: WorktreeMap) -> None:
    wm.claim(record("one", "src/a"))
    before = wm.registry_path.read_text()
    with pytest.raises(OwnershipConflictError):
        wm.claim(record("two", "src/a/b.py"))
    assert wm.registry_path.read_text() == before


def test_protected_and_escaping_paths(wm: WorktreeMap) -> None:
    with pytest.raises(ProtectedPathError):
        wm.claim(record("ci", ".github/workflows/ci.yml"))
    wm.claim(record("ci", ".github/workflows/ci.yml"), allow_protected=True)
    with pytest.raises(ValueError):
        record("escape", "../outside")
    with pytest.raises(ValueError):
        record("abs", "/etc/passwd")


def test_finished_slices_free_their_paths(wm: WorktreeMap) -> None:
    wm.claim(record("one", "src/a"))
    with wm.transaction() as registry:
        registry.slices["one"].status = "abandoned"
    wm.claim(record("two", "src/a"))


# (b) GitOps BLOCKERs


@pytest.mark.parametrize(
    ("path", "line", "message"),
    [
        ("scripts/deploy.sh", "kubectl apply -k manifests/overlays/prod", "imperative kubectl apply"),
        ("scripts/deploy.sh", "kubectl -n prod delete pod web-0", "imperative kubectl delete"),
        ("src/ops/fix.py", 'run(["sh", "-c", "kubectl edit deploy/web"])', "imperative kubectl edit"),
        ("Makefile", "\tdocker compose -f prod.yml up -d", "imperative docker compose up"),
        ("scripts/vm.sh", "docker-compose exec db psql", "imperative docker compose exec"),
        ("scripts/vm.sh", "gcloud compute ssh vm-1 --zone us-central1-a", "imperative gcloud compute ssh"),
        ("infra/run.sh", "terraform apply -auto-approve", "imperative terraform apply"),
        (".github/workflows/ci.yml", "      - uses: actions/checkout@main", "floating ref @main"),
        ("Dockerfile", "FROM python:latest", "floating tag :latest"),
        ("manifests/base/web.yaml", "        image: ghcr.io/acme/web:latest", "floating tag :latest"),
    ],
)
def test_imperative_or_floating_lines_are_blockers(path: str, line: str, message: str) -> None:
    findings = scan_diff(make_diff(path, line))
    assert [(f.vector, f.path, f.line, f.message) for f in findings] == [("gitops", path, 1, message)]


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("scripts/triage.sh", "kubectl get pods -n prod"),
        ("scripts/triage.sh", "docker compose ps"),
        ("scripts/triage.sh", "# never run kubectl apply here"),
        ("README.md", "kubectl apply -k manifests/overlays/prod"),
        ("tests/test_x.py", 'DIFF = "kubectl apply -f x"'),
        (".github/workflows/ci.yml", "      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"),
        ("Dockerfile", "FROM python:3.11.9-slim@sha256:" + "0" * 64),
        ("src/app.py", 'BRANCH = "user@main.example"'),  # floating refs only checked in pinnable files
    ],
)
def test_read_only_pinned_and_documented_lines_pass(path: str, line: str) -> None:
    assert scan_diff(make_diff(path, line)) == []


def test_loc_cap_counts_nonblank_runtime_lines_only() -> None:
    runtime = make_diff("src/big.py", *[f"x{i} = {i}" for i in range(6)], "", removed=("old = 1", ""))
    tests_only = make_diff("tests/test_big.py", *["assert True"] * 50)
    findings = scan_diff(runtime + tests_only, loc_cap=6)
    assert [f.message for f in findings] == ["7 changed LoC exceeds cap 6"]
    assert scan_diff(runtime + tests_only, loc_cap=7) == []


def test_scope_findings_for_unowned_and_protected_paths() -> None:
    diff = make_diff("src/a/x.py", "x = 1") + make_diff("sql/001.sql", "SELECT 1;")
    findings = scan_diff(diff, owned_paths=["src/a"], protected_paths=("sql",))
    assert [(f.path, f.message) for f in findings] == [
        ("sql/001.sql", "outside owned_paths"),
        ("sql/001.sql", "protected path"),
    ]


def test_diff_parser_ignores_content_that_looks_like_headers() -> None:
    diff = make_diff("sql/m.sql", "++ added", removed=("-- old comment",))
    (only,) = parse_unified_diff(diff)
    assert (only.path, only.added, only.deleted) == ("sql/m.sql", [(1, "++ added")], ["-- old comment"])


# (c) SHA-pinned ship gate


def test_verdict_rounds_and_harness_separation(wm: WorktreeMap) -> None:
    wm.claim(record("s", "src/s"))
    with pytest.raises(IntegrityGateError, match="differ"):
        write_verdict(wm, "s", head=SHA_A, findings=[], enforcer_harness="claude-code")
    blocker = scan_diff(make_diff("src/s/x.sh", "kubectl apply -f x.yaml"))
    assert write_verdict(wm, "s", head=SHA_A, findings=blocker).round == 1
    assert write_verdict(wm, "s", head=SHA_A, findings=blocker).round == 2
    with pytest.raises(IntegrityGateError, match="escalate"):
        write_verdict(wm, "s", head=SHA_A, findings=blocker)


def test_ship_gate_requires_pass_on_exact_head(wm: WorktreeMap) -> None:
    wm.claim(record("s", "src/s"))
    with pytest.raises(IntegrityGateError, match="no RTIE verdict"):
        assert_ship_allowed(wm, "s", SHA_A)
    blocker = scan_diff(make_diff("Dockerfile", "FROM x:latest"))
    write_verdict(wm, "s", head=SHA_A, findings=blocker)
    with pytest.raises(IntegrityGateError, match="BLOCKER"):
        assert_ship_allowed(wm, "s", SHA_A)
    write_verdict(wm, "s", head=SHA_A, findings=[])
    assert assert_ship_allowed(wm, "s", SHA_A).status == "PASS"
    with pytest.raises(IntegrityGateError, match="re-run Stage 4"):
        assert_ship_allowed(wm, "s", SHA_B)


def test_one_byte_change_after_pass_blocks_shipping(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = ["--base-dir", str(repo), "--json"]
    assert cli.main([*base, "isolate", "feat-x", "--owned", "src/x", "--harness", "claude-code",
                     "--base", "main"]) == 0
    wt = repo / ".havcon-worktrees" / "demo" / "feat-x"
    (wt / "src" / "x").mkdir(parents=True)
    (wt / "src" / "x" / "app.py").write_text("VALUE = 1\n")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "add app")
    assert cli.main([*base, "enforce-static", "feat-x", "--base", "main"]) == 0
    assert cli.main([*base, "verify-ship-gate", "feat-x"]) == 0
    capsys.readouterr()

    (wt / "src" / "x" / "app.py").write_text("VALUE = 2\n")  # one byte, uncommitted
    assert cli.main([*base, "verify-ship-gate", "feat-x"]) == 1
    assert "uncommitted" in json.loads(capsys.readouterr().out)["message"]

    git(wt, "commit", "-qam", "tweak")  # same byte, committed: HEAD moves
    assert cli.main([*base, "verify-ship-gate", "feat-x"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "IntegrityGateError"
    verified = WorktreeMap(WorkspaceSpec(repo="demo", base_dir=repo)).get("feat-x").rtie_verdict
    assert verified is not None and verified.verified_head_sha != head_sha(wt)


def test_cli_enforce_static_records_blocker(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = ["--base-dir", str(repo), "--json"]
    cli.main([*base, "isolate", "deploy", "--owned", "scripts", "--harness", "codex-cli", "--base", "main"])
    wt = repo / ".havcon-worktrees" / "demo" / "deploy"
    (wt / "scripts").mkdir()
    (wt / "scripts" / "go.sh").write_text("kubectl apply -k manifests/overlays/prod\n")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "deploy script")
    capsys.readouterr()
    assert cli.main([*base, "enforce-static", "deploy", "--base", "main"]) == 1
    verdict = json.loads(capsys.readouterr().out)
    assert verdict["status"] == "BLOCKER"
    assert verdict["findings"][0]["message"] == "imperative kubectl apply"
    assert cli.main([*base, "isolate", "dup", "--owned", "scripts/x", "--harness", "c", "--no-git"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "OwnershipConflictError"


# (d) gc


def test_gc_moves_merged_entries_into_history(wm: WorktreeMap) -> None:
    for sid in ("c-active", "b-merged", "a-abandoned"):
        wm.claim(record(sid, f"src/{sid}"))
    write_verdict(wm, "b-merged", head=SHA_A, findings=[])
    with wm.transaction() as registry:
        registry.slices["a-abandoned"].status = "abandoned"

    def merged(rec: SliceRecord) -> bool:
        return rec.rtie_verdict is not None and rec.rtie_verdict.verified_head_sha == SHA_A

    removed = wm.gc(merged)
    assert [r.slice_id for r in removed] == ["a-abandoned", "b-merged"]
    registry = wm.read()
    assert list(registry.slices) == ["c-active"]
    assert [(r.slice_id, r.status) for r in registry.history] == [
        ("a-abandoned", "abandoned"),
        ("b-merged", "merged"),
    ]
    assert wm.gc(merged) == []
    wm.claim(record("reuse", "src/b-merged"))  # merged paths are free again


def test_cli_gc_uses_verified_sha_ancestry(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = ["--base-dir", str(repo), "--json"]
    cli.main([*base, "isolate", "fresh", "--owned", "src/f", "--harness", "claude-code", "--base", "main"])
    cli.main([*base, "isolate", "done", "--owned", "src/d", "--harness", "claude-code", "--base", "main"])
    wt = repo / ".havcon-worktrees" / "demo" / "done"
    (wt / "d.txt").write_text("d\n")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "done")
    wm = WorktreeMap(WorkspaceSpec(repo="demo", base_dir=repo))
    write_verdict(wm, "done", head=head_sha(wt), findings=[])
    git(repo, "merge", "-q", "--ff-only", "feat/done")
    capsys.readouterr()
    assert cli.main([*base, "gc", "--base", "main", "--remove-worktrees"]) == 0
    assert json.loads(capsys.readouterr().out) == {"removed": ["done"]}  # fresh branch is kept
    assert not wt.exists()
    assert list(wm.read().slices) == ["fresh"]


def test_unknown_slice_is_an_error(wm: WorktreeMap) -> None:
    with pytest.raises(WorktreeMapError):
        wm.get("missing")
