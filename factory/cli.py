"""havcon factory CLI: `python -m factory.cli [--json] <command>`. Exit 0 ok, 1 blocked or rejected, 2 usage."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory import rtie
from factory.worktree_map import SliceRecord, WorkspaceSpec, WorktreeMap, WorktreeMapError


def _base_dir() -> Path:
    """Main checkout root, even when run from inside a linked worktree."""
    common = rtie.git(Path.cwd(), "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    return Path(common).parent


def _emit(args: argparse.Namespace, payload: dict[str, Any], text: str) -> None:
    print(json.dumps(payload, indent=2, default=str) if args.json else text)


def _is_merged(base: str, cwd: Path) -> Callable[[SliceRecord], bool]:
    def check(rec: SliceRecord) -> bool:  # needs a verdict: a fresh branch is trivially an ancestor of base
        v = rec.rtie_verdict
        cmd = ["git", "merge-base", "--is-ancestor", v.verified_head_sha if v else "", base]
        return v is not None and subprocess.run(cmd, cwd=cwd, capture_output=True, check=False).returncode == 0

    return check


def cmd_status(args: argparse.Namespace, wm: WorktreeMap) -> int:
    registry = wm.read()
    lines = [f"{wm.spec.repo}: {len(registry.slices)} slices, {len(registry.history)} in history"]
    for sid, rec in sorted(registry.slices.items()):
        v = rec.rtie_verdict
        verdict = f"{v.status}@{v.verified_head_sha[:12]} r{v.round}" if v else "unverified"
        lines.append(f"  {sid:<24} {rec.status:<10} {verdict:<28} {', '.join(rec.owned_paths)}")
    _emit(args, registry.model_dump(mode="json"), "\n".join(lines))
    return 0


def cmd_isolate(args: argparse.Namespace, wm: WorktreeMap) -> int:
    path = wm.spec.root / args.slice
    record = SliceRecord(slice_id=args.slice, branch=f"feat/{args.slice}", path=str(path),
                         builder_harness=args.harness, owned_paths=args.owned)
    wm.claim(record, allow_protected=args.allow_protected)
    if not args.no_git:
        try:
            rtie.git(wm.spec.base_dir, "worktree", "add", str(path), "-b", record.branch, args.base)
        except subprocess.CalledProcessError:
            wm.release(record.slice_id)  # keep registry and git in step
            raise
    _emit(args, record.model_dump(mode="json"), f"claimed {record.slice_id} at {path}")
    return 0


def cmd_enforce_static(args: argparse.Namespace, wm: WorktreeMap) -> int:
    record = wm.get(args.slice)
    cwd = Path(record.path)
    findings = rtie.scan_diff(rtie.branch_diff(cwd, args.base), loc_cap=args.loc_cap,
                              owned_paths=record.owned_paths, protected_paths=wm.spec.protected_paths)
    verdict = rtie.write_verdict(wm, args.slice, head=rtie.head_sha(cwd), findings=findings,
                                 enforcer_harness=args.enforcer)
    lines = [f"{verdict.status} {args.slice}@{verdict.verified_head_sha[:12]} round {verdict.round}"]
    lines += [f"  [{f.vector}] {f.path}:{f.line or '-'} {f.message}" for f in verdict.findings]
    _emit(args, verdict.model_dump(mode="json"), "\n".join(lines))
    return 0 if verdict.status == "PASS" else 1


def cmd_verify_ship_gate(args: argparse.Namespace, wm: WorktreeMap) -> int:
    cwd = Path(wm.get(args.slice).path)
    if rtie.git(cwd, "status", "--porcelain").strip():
        raise rtie.IntegrityGateError(f"{args.slice}: uncommitted changes after RTIE")
    verdict = rtie.assert_ship_allowed(wm, args.slice, rtie.head_sha(cwd))
    payload = {"slice": args.slice, "ship_allowed": True, **verdict.model_dump(mode="json")}
    _emit(args, payload, f"ship allowed: {args.slice}@{verdict.verified_head_sha[:12]}")
    return 0


def cmd_gc(args: argparse.Namespace, wm: WorktreeMap) -> int:
    removed = wm.gc(_is_merged(args.base, wm.spec.base_dir))
    if args.remove_worktrees:
        for rec in removed:
            if Path(rec.path).exists():
                rtie.git(wm.spec.base_dir, "worktree", "remove", rec.path)
        rtie.git(wm.spec.base_dir, "worktree", "prune")
    names = [r.slice_id for r in removed]
    _emit(args, {"removed": names}, f"gc: {', '.join(names) or 'nothing to collect'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="havcon-factory", description=__doc__)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--repo", help="registry name (default: main checkout directory name)")
    parser.add_argument("--base-dir", type=Path, help="directory holding .havcon-worktrees/")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="list slices and verdicts").set_defaults(func=cmd_status)

    iso = sub.add_parser("isolate", help="claim owned_paths and create the slice worktree")
    iso.add_argument("slice")
    iso.add_argument("--owned", nargs="+", required=True, metavar="PATH")
    iso.add_argument("--harness", required=True, help="builder harness, e.g. claude-code")
    iso.add_argument("--base", default="origin/main")
    iso.add_argument("--allow-protected", action="store_true")
    iso.add_argument("--no-git", action="store_true", help="registry only; skip git worktree add")
    iso.set_defaults(func=cmd_isolate)

    enf = sub.add_parser("enforce-static", help="run the deterministic RTIE scan and record a verdict")
    enf.add_argument("slice")
    enf.add_argument("--base", default="origin/main")
    enf.add_argument("--loc-cap", type=int, default=rtie.DEFAULT_LOC_CAP)
    enf.add_argument("--enforcer", default=rtie.STATIC_ENFORCER)
    enf.set_defaults(func=cmd_enforce_static)

    ship = sub.add_parser("verify-ship-gate", help="exit 0 only if PASS matches HEAD and the tree is clean")
    ship.add_argument("slice")
    ship.set_defaults(func=cmd_verify_ship_gate)

    gc = sub.add_parser("gc", help="move merged or abandoned slices into history")
    gc.add_argument("--base", default="origin/main")
    gc.add_argument("--remove-worktrees", action="store_true")
    gc.set_defaults(func=cmd_gc)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        base_dir = (args.base_dir or _base_dir()).resolve()
        wm = WorktreeMap(WorkspaceSpec(repo=args.repo or base_dir.name, base_dir=base_dir))
        return int(args.func(args, wm))
    except (WorktreeMapError, rtie.IntegrityGateError, ValueError) as exc:
        _emit(args, {"error": type(exc).__name__, "message": str(exc)}, f"error: {exc}")
        return 1
    except subprocess.CalledProcessError as exc:
        message = f"git {' '.join(exc.cmd[1:])}: {(exc.stderr or '').strip()}"
        _emit(args, {"error": "GitError", "message": message}, f"error: {message}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
