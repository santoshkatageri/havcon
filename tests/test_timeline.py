"""Offline proof for the read-only release timeline API. Synthetic fixtures, simulated principal, no network."""

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from src.api.releases import (
    NOT_FOUND,
    InMemoryReleaseSource,
    Principal,
    ReleaseRecord,
    create_app,
)
from src.domain.release import InMemoryEvidenceStore, Observation, Revision, Scope

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
ORG = UUID("aaaaaaaa-1111-4111-8111-111111111111")
OTHER_ORG = UUID("bbbbbbbb-1111-4111-8111-111111111111")
PROJECT = UUID("22222222-2222-4222-8222-222222222222")
OTHER_PROJECT = UUID("33333333-3333-4333-8333-333333333333")
REPO, REL, BOT, D = "acme/payments-ops", "rel-1", "release-bot", "sha256:" + "e" * 64
REV = Revision("a" * 40, "b" * 40, "sha256:" + "1" * 64, "sha256:" + "2" * 64)
SECRET_REV = Revision("f" * 40, "9" * 40, "sha256:" + "7" * 64, "sha256:" + "8" * 64)


def obs(scope, attempt, signal, result, minutes, revision=REV):
    return Observation(source="github-actions", run_id="run-7", attempt=attempt, event_id=f"evt-{signal}",
                       scope=scope, revision=revision, observed_at=NOW - timedelta(minutes=minutes),
                       identity_id=BOT, signal=signal, result=result, evidence_digest=D, payload_digest=D)


def record(org=ORG, project=PROJECT, repo=REPO, revision=REV):
    scope = Scope(org, project, "staging", "payments-api")
    events = (obs(scope, 1, "access", "denied", 9, revision),
              obs(scope, 2, "access", "pass", 5, revision), obs(scope, 2, "revision_change", "changed", 4, revision),
              obs(scope, 2, "user_journey", "fail", 3, revision))
    return ReleaseRecord(REL, scope, repo, revision, BOT, events)


def fixture_records():
    """Same release ID in the caller's project, another tenant, another project and an unauthorized repo."""
    return [record(), record(org=OTHER_ORG, revision=SECRET_REV), record(project=OTHER_PROJECT, revision=SECRET_REV),
            ReleaseRecord("rel-2", Scope(ORG, PROJECT, "staging", "payments-api"), "acme/hidden-ops", SECRET_REV, BOT)]


def fixture_principal():
    return Principal("user-1", ORG, {PROJECT: frozenset({REPO})})


def client(records=None, principal=None):
    p = principal or fixture_principal()
    return TestClient(create_app(InMemoryReleaseSource(records or fixture_records()), lambda: p, lambda: NOW))


def url(project=PROJECT, release=REL):
    return f"/projects/{project}/releases/{release}/timeline"


def test_permitted_caller_sees_exact_failed_step_and_hold_reasons():
    r = client().get(url())
    assert r.status_code == 200
    body = r.json()
    step = body["failed_step"]
    assert (step["attempt"], step["signal"], step["result"]) == (2, "user_journey", "fail")
    assert step["evidence_id"] == str(InMemoryEvidenceStore.evidence_id(record().events[3]))
    assert body["decision"]["state"] == "HOLD"
    assert "failed: user_journey result 'fail'" in body["decision"]["reasons"]
    assert step["evidence_id"] in body["decision"]["evidence_ids"]
    assert body["revision"]["source_sha"] == REV.source_sha and body["repository"] == REPO


def test_all_attempts_returned_in_stable_order():
    first = client().get(url()).json()
    assert [(a["attempt"], [e["signal"] for e in a["events"]]) for a in first["attempts"]] == [
        (1, ["access"]), (2, ["access", "revision_change", "user_journey"])]
    assert first["attempts"][0]["events"][0]["failed"] is True
    shuffled = record()
    events = list(shuffled.events)
    random.Random(7).shuffle(events)
    again = client([ReleaseRecord(REL, shuffled.scope, REPO, REV, BOT, tuple(events))]).get(url()).json()
    assert again == first


@pytest.mark.parametrize("principal,project,release", [
    (Principal("user-2", OTHER_ORG, {}), PROJECT, REL),  # other tenant granted nothing
    (fixture_principal(), OTHER_PROJECT, REL),  # same release ID, unauthorized project
    (fixture_principal(), PROJECT, "rel-2"),  # authorized project, unauthorized repository
    (fixture_principal(), PROJECT, "rel-missing"),  # control: does not exist
])
def test_out_of_scope_release_reveals_nothing(principal, project, release):
    r = client(principal=principal).get(url(project, release))
    assert r.status_code == 404 and r.json() == {"detail": NOT_FOUND}
    assert SECRET_REV.source_sha not in r.text and REV.source_sha not in r.text


def test_other_tenant_sees_only_its_own_release():
    tenant_b = Principal("user-2", OTHER_ORG, {PROJECT: frozenset({REPO})})
    body = client(principal=tenant_b).get(url()).json()
    assert body["revision"]["source_sha"] == SECRET_REV.source_sha
    assert REV.source_sha not in str(body)


def test_project_grant_without_matching_repo_reveals_nothing():
    r = client(principal=Principal("user-1", ORG, {PROJECT: frozenset()})).get(url())
    assert r.status_code == 404


def with_events(*events):
    base = record()
    return ReleaseRecord(REL, base.scope, REPO, REV, BOT, tuple(events))


def body_for(rec):
    r = client([rec]).get(url())
    assert r.status_code == 200
    return r.json()


def passing(scope, attempt, minutes):
    return [obs(scope, attempt, "access", "pass", minutes), obs(scope, attempt, "revision_change", "changed", minutes),
            obs(scope, attempt, "user_journey", "pass", minutes)]


def test_mixed_record_drops_other_scope_observations():
    base = record()
    foreign = [replace(obs(Scope(OTHER_ORG, PROJECT, "staging", "payments-api"), 3, "user_journey", "fail", 1,
                           SECRET_REV), run_id="run-x"),
               obs(Scope(ORG, PROJECT, "prod", "payments-api"), 3, "access", "denied", 1, SECRET_REV)]
    body = body_for(with_events(*base.events, *foreign))
    assert SECRET_REV.source_sha not in str(body) and "run-x" not in str(body)
    assert body == client().get(url()).json()
    assert body["failed_step"]["signal"] == "user_journey"


def test_review_ready_has_no_failed_step():
    scope = record().scope
    body = body_for(with_events(obs(scope, 1, "access", "denied", 9), *passing(scope, 2, 3)))
    assert body["decision"]["state"] == "REVIEW_READY" and body["failed_step"] is None


@pytest.mark.parametrize("case", ["stale", "superseded", "ambiguous", "two_failures"])
def test_unattributable_hold_has_null_failed_step(case):
    scope = record().scope
    events = {
        # failure only in an older attempt; latest attempt is missing evidence instead
        "stale": [obs(scope, 1, "user_journey", "fail", 9), obs(scope, 2, "access", "pass", 3)],
        # failure on this revision, but the latest attempt retargeted another revision
        "superseded": [*passing(scope, 1, 9)[:2], obs(scope, 1, "user_journey", "fail", 9),
                       obs(scope, 2, "access", "pass", 3, SECRET_REV)],
        # a failing run plus an unrelated run: evaluator refuses to stitch
        "ambiguous": [*passing(scope, 1, 3)[:2], obs(scope, 1, "user_journey", "fail", 3),
                      *(replace(e, run_id="run-8") for e in passing(scope, 1, 2))],
        "two_failures": [obs(scope, 1, "access", "denied", 3), obs(scope, 1, "revision_change", "changed", 3),
                         obs(scope, 1, "user_journey", "fail", 3)],
    }[case]
    body = body_for(with_events(*events))
    assert body["decision"]["state"] == "HOLD" and body["decision"]["reasons"]
    assert body["failed_step"] is None


def test_equal_timestamps_are_order_independent():
    scope = record().scope
    events = [*passing(scope, 1, 3)[:2], obs(scope, 1, "user_journey", "fail", 3),
              *(replace(e, run_id="run-0") for e in passing(scope, 1, 3))]
    first = body_for(with_events(*events))
    for seed in range(5):
        random.Random(seed).shuffle(events)
        assert body_for(with_events(*events)) == first


def test_conflicting_variants_of_one_event_order_deterministically():
    scope = record().scope
    a = obs(scope, 1, "user_journey", "fail", 3)
    b = replace(a, result="pass", identity_id="other-bot")  # same evidence ID, signal and timestamp
    rest = passing(scope, 1, 3)[:2]
    first = body_for(with_events(*rest, a, b))
    assert first == body_for(with_events(*rest, b, a))
    (evs,) = [att["events"] for att in first["attempts"]]
    assert [(e["result"], e["identity_id"]) for e in evs if e["signal"] == "user_journey"] == [
        ("fail", BOT), ("pass", "other-bot")]
    assert first["failed_step"] is None and first["decision"]["state"] == "HOLD"


def test_repeated_identical_failure_and_rejected_citations_keep_failed_step():
    scope = record().scope
    fail = obs(scope, 1, "user_journey", "fail", 3)
    rejected = [replace(obs(scope, 1, "access", "denied", -1), event_id="evt-future"),
                replace(obs(scope, 1, "user_journey", "fail", 2), event_id="evt-imposter", identity_id="other-bot")]
    body = body_for(with_events(*passing(scope, 1, 3)[:2], fail, fail, *rejected))
    assert body["decision"]["state"] == "HOLD"
    step = body["failed_step"]
    assert step["evidence_id"] == str(InMemoryEvidenceStore.evidence_id(fail)) and step["identity_id"] == BOT


def test_api_is_read_only_and_ignores_client_asserted_scope():
    c = client(principal=Principal("user-2", OTHER_ORG, {}))
    for method in ("post", "put", "patch", "delete"):
        assert getattr(c, method)(url()).status_code == 405
    r = c.get(url(), headers={"x-havcon-org": str(ORG), "authorization": "Bearer fake"}, params={"org_id": str(ORG)})
    assert r.status_code == 404
    assert c.get("/openapi.json").status_code == 404
