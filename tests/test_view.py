"""Offline proof for the read-only release timeline view, plus a loopback browser fixture.

Run the tests:   python -m pytest -q tests/test_view.py
Serve fixtures:  python -m tests.test_view [--port 8765]   (binds 127.0.0.1 only)
"""

import argparse
import re
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from fastapi.testclient import TestClient

from src.api.releases import (
    NOT_FOUND,
    InMemoryReleaseSource,
    Principal,
    ReleaseRecord,
    create_app,
)
from tests.test_timeline import (
    BOT,
    NOW,
    OTHER_PROJECT,
    PROJECT,
    REL,
    REPO,
    REV,
    SECRET_REV,
    fixture_records,
    obs,
    passing,
    record,
    url,
)

ASSETS = Path(__file__).resolve().parents[1] / "frontend" / "src" / "releases"
FILES = {"index.html": "text/html; charset=utf-8", "timeline.js": "text/javascript; charset=utf-8",
         "timeline.css": "text/css; charset=utf-8"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'none'; "
       "font-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
HOSTILE_REPO = 'acme/<img src=x onerror="alert(1)">'
HOSTILE_ID = "<script>alert('id')</script>"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
STALE_JS = r"/^stale: ignored (\S+) event ([0-9a-f-]{36})$/"


def view_records():
    """Reuses the timeline fixtures; each release ID exercises one view state."""
    scope = record().scope
    rec = lambda rid, *evs, repo=REPO: ReleaseRecord(rid, scope, repo, REV, BOT, tuple(evs))
    return [*fixture_records(),  # rel-1 HOLD with failed step; rel-2 and other tenants/projects denied
            rec("rel-empty"),
            rec("rel-ready", *passing(scope, 1, 3)),
            rec("rel-expiring", *passing(scope, 1, 14.75)),  # readiness lapses 15 s after evaluation
            rec("rel-stale", obs(scope, 1, "access", "pass", 3), obs(scope, 1, "revision_change", "changed", 20),
                obs(scope, 1, "user_journey", "pass", 3)),
            rec("rel-unattributed", obs(scope, 1, "access", "denied", 3), *passing(scope, 1, 3)[1:2],
                obs(scope, 1, "user_journey", "fail", 3)),
            rec("rel-hostile", *(replace(e, identity_id=HOSTILE_ID) for e in passing(scope, 1, 3)), repo=HOSTILE_REPO),
            rec("rel-slow", *passing(scope, 1, 3)), rec("rel-error")]


class FixtureSource(InMemoryReleaseSource):
    """Offline source: rel-error raises, rel-slow sleeps (live only), live mode re-bases events onto real time."""

    def __init__(self, live: bool) -> None:
        super().__init__(view_records())
        self.live = live

    def get(self, org_id, project_id, release_id):
        if release_id == "rel-error":
            raise RuntimeError("synthetic source failure")
        if self.live and release_id == "rel-slow":
            time.sleep(4)
        r = super().get(org_id, project_id, release_id)
        if r is None or not self.live:
            return r
        shift = datetime.now(UTC) - NOW
        return replace(r, events=tuple(replace(e, observed_at=e.observed_at + shift) for e in r.events))


def view_principal():
    return Principal("user-1", record().scope.org_id, {PROJECT: frozenset({REPO, HOSTILE_REPO})})


def fixture_app(live: bool = False) -> FastAPI:
    """The existing timeline app with the static view mounted same-origin under /releases/."""
    clock = (lambda: datetime.now(UTC)) if live else (lambda: NOW)
    app = create_app(FixtureSource(live), view_principal, clock)
    headers = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
               "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}

    @app.get("/releases/{name}")
    def asset(name: str) -> Response:
        if name not in FILES:
            raise HTTPException(status_code=404)
        return Response((ASSETS / name).read_bytes(), media_type=FILES[name], headers=headers)

    @app.get("/releases/")
    def index() -> Response:
        return asset("index.html")

    return app


def client():
    return TestClient(fixture_app(), raise_server_exceptions=False)


def asset_text(name):
    r = client().get(f"/releases/{name}")
    assert r.status_code == 200 and r.headers["content-security-policy"] == CSP
    assert r.headers["x-content-type-options"] == "nosniff"
    return r.text


def timeline(release, project=PROJECT):
    return client().get(url(project, release))


def test_assets_are_same_origin_and_dependency_free():
    html = asset_text("")
    assert html == (ASSETS / "index.html").read_text()
    refs = re.findall(r'(?:src|href|action)="([^"]*)"', html)
    assert sorted(refs) == ["", "#main", "timeline.css", "timeline.js"]
    for name in FILES:
        text = (ASSETS / name).read_text()
        assert not re.search(r"https?:|//[a-z]|@import|url\(|<script>", text, re.IGNORECASE), name
    assert client().get("/releases/../src/api/releases.py").status_code == 404


def test_served_html_ids_are_unique_and_view_targets_result_section():
    html, js = asset_text(""), asset_text("timeline.js")
    ids = re.findall(r'\sid="([^"]*)"', html)
    assert ids and len(ids) == len(set(ids)), ids
    assert re.search(r'<input id="release" name="release"', html)
    assert re.search(r'<section id="release-content"', html)
    assert 'const view = $("release-content");' in js
    assert '$("release").value' in js and 'params.get("release")' in js


def test_script_never_injects_html_and_only_gets_the_existing_route():
    js = asset_text("timeline.js")
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "Function(",
                 "DOMParser", "createContextualFragment", "srcdoc", "XMLHttpRequest", "WebSocket", "sendBeacon"):
        assert sink not in js, sink
    assert js.count("fetch(") == 1 and 'method: "GET"' in js and 'credentials: "same-origin"' in js
    assert "`/projects/${encodeURIComponent(project)}/releases/${encodeURIComponent(release)}/timeline`" in js
    assert any(getattr(r, "path", "") == "/projects/{project_id}/releases/{release_id}/timeline"
               for r in fixture_app().routes)
    assert "textContent" in js and "createTextNode" in js
    assert '!k.startsWith("on")' in js  # no event-handler attributes from data


def test_no_release_controls():
    html, js = asset_text(""), asset_text("timeline.js")
    assert re.findall(r"<button[^>]*>([^<]*)</button>", html) == ["Show timeline"]
    assert not re.search(r"<(input|button)[^>]*type=\"(button|reset)\"", html)
    assert re.search(r'<form[^>]*method="get"', html) and "method=\"post\"" not in html.lower()
    assert not re.search(r"""el\(\s*["'](button|form|input|select|textarea)""", js)
    assert not re.search(r"approve|dispatch|deploy", "".join(re.findall(r"<button[^>]*>[^<]*</button>", html)), re.IGNORECASE)
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client(), method)(url()).status_code == 405


def test_hold_shows_target_commit_failure_and_linkable_evidence():
    body = timeline(REL).json()
    assert (body["environment"], body["target_id"], body["revision"]["source_sha"]) == ("staging", "payments-api",
                                                                                         REV.source_sha)
    assert body["decision"]["state"] == "HOLD" and "failed: user_journey result 'fail'" in body["decision"]["reasons"]
    step = body["failed_step"]
    assert (step["attempt"], step["signal"]) == (2, "user_journey")
    anchors = {e["evidence_id"] for a in body["attempts"] for e in a["events"]}
    assert all(UUID_RE.fullmatch(i) for i in anchors)
    assert step["evidence_id"] in anchors and set(body["decision"]["evidence_ids"]) <= anchors
    js = asset_text("timeline.js")
    assert '"evidence-" + eid.toLowerCase()' in js and 'href: "#" + id' in js and '"aria-label": `Evidence' in js
    assert 'tabindex: own ? "-1"' in js and "(not in this timeline)" in js


def test_empty_release_has_no_attempts():
    body = timeline("rel-empty").json()
    assert body["attempts"] == [] and body["failed_step"] is None and body["decision"]["state"] == "HOLD"
    assert "No attempts recorded" in asset_text("timeline.js")


@pytest.mark.parametrize("project,release", [(OTHER_PROJECT, REL), (PROJECT, "rel-2"), (PROJECT, "rel-missing")])
def test_denied_reveals_nothing_and_view_clears(project, release):
    r = timeline(release, project)
    assert r.status_code == 404 and r.json() == {"detail": NOT_FOUND}
    assert SECRET_REV.source_sha not in r.text and REV.source_sha not in r.text
    js = asset_text("timeline.js")
    assert "[401, 403, 404].includes(res.status)" in js
    denied = js[js.index("[401, 403, 404]"):js.index("render(body);")]
    assert denied.count("clearRelease();") == 2  # denied and failed both drop prior data


def test_stale_evidence_is_marked_from_the_evaluator_reason():
    body = timeline("rel-stale").json()
    assert body["decision"]["state"] == "HOLD"
    stale = [r for r in body["decision"]["reasons"] if r.startswith("stale:")]
    assert len(stale) == 1
    m = re.fullmatch(STALE_JS[2:-2], stale[0])
    assert m and m[1] == "revision_change"
    assert m[2] in {e["evidence_id"] for a in body["attempts"] for e in a["events"]}
    assert STALE_JS in asset_text("timeline.js")


def test_review_ready_expiry_is_exact_and_expired_data_is_cleared():
    ready, expiring = timeline("rel-ready").json(), timeline("rel-expiring").json()
    assert ready["decision"]["state"] == expiring["decision"]["state"] == "REVIEW_READY"
    assert ready["failed_step"] is None
    assert expiring["decision"]["expires_at"] == (NOW + timedelta(seconds=15)).isoformat()
    js = asset_text("timeline.js")
    expire = js[js.index("const expire"):js.index("async function load")]
    assert "clearRelease();" in expire and "Date.parse(d.expires_at) - Date.now()" in expire


def test_unattributable_hold_has_no_failed_step():
    body = timeline("rel-unattributed").json()
    assert body["decision"]["state"] == "HOLD" and body["failed_step"] is None
    assert "No single failed step can be attributed" in asset_text("timeline.js")


def test_superseded_and_failed_requests_clear_prior_data():
    assert timeline("rel-error").status_code == 500
    js = asset_text("timeline.js")
    load = js[js.index("async function load"):js.index("function start")]
    assert load.index("controller.abort()") < load.index("clearRelease();") < load.index("fetch(")
    assert load.count("if (mine !== seq) return") == 2
    assert "body.release_id !== release" in load and "!valid(body)" in load


def test_hostile_strings_are_plain_json_text():
    r = timeline("rel-hostile")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert body["repository"] == HOSTILE_REPO
    assert {e["identity_id"] for a in body["attempts"] for e in a["events"]} == {HOSTILE_ID}
    assert any(HOSTILE_ID in reason for reason in body["decision"]["reasons"])


def test_live_fixture_rebases_onto_real_time_and_stays_loopback():
    live = TestClient(fixture_app(live=True))
    body = live.get(url(PROJECT, "rel-expiring")).json()
    left = datetime.fromisoformat(body["decision"]["expires_at"]) - datetime.now(UTC)
    assert timedelta(seconds=10) < left <= timedelta(seconds=15)
    with pytest.raises(SystemExit):
        main(["--host", "0.0.0.0"])


def main(argv=None):
    p = argparse.ArgumentParser(description="Serve the release view against offline fixtures on loopback.")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args(argv)
    if args.host not in ("127.0.0.1", "::1", "localhost"):
        raise SystemExit("fixture serves loopback only")
    import uvicorn
    base = f"http://{args.host}:{args.port}/releases/?project={PROJECT}&release="
    print("Scenarios:", *(f"  {base}{rid}" for rid in (
        REL, "rel-empty", "rel-2", "rel-ready", "rel-expiring", "rel-stale", "rel-unattributed", "rel-hostile",
        "rel-slow", "rel-error")), f"  denied project: {base.replace(str(PROJECT), str(OTHER_PROJECT))}{REL}", sep="\n")
    uvicorn.run(fixture_app(live=True), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
