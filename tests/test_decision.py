"""Offline proof for the release decision gates. Synthetic fixtures only."""

import dataclasses
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

import src.services.release as release
from src.domain.release import InMemoryEvidenceStore, InvalidEvidence, Observation, Revision, Scope
from src.services.release import Decision, DecisionState, evaluate

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
ORG = UUID("aaaaaaaa-1111-4111-8111-111111111111")
PROJECT = UUID("22222222-2222-4222-8222-222222222222")
SCOPE = Scope(ORG, PROJECT, "staging", "payments-api")
OTHER_TENANT = Scope(UUID("bbbbbbbb-1111-4111-8111-111111111111"), PROJECT, "staging", "payments-api")
OTHER_PROJECT = Scope(ORG, UUID("33333333-3333-4333-8333-333333333333"), "staging", "payments-api")
OTHER_TARGET = Scope(ORG, PROJECT, "staging", "ledger-api")
D = "sha256:" + "e" * 64
REV = Revision("a" * 40, "b" * 40, "sha256:" + "1" * 64, "sha256:" + "2" * 64)
OLD = Revision("c" * 40, "b" * 40, "sha256:" + "3" * 64, "sha256:" + "4" * 64)
BOT = "release-bot"
HOLD, READY = DecisionState.HOLD, DecisionState.REVIEW_READY


def obs(signal, result, **kw):
    base = dict(source="github-actions", run_id="run-7", attempt=1, event_id=f"evt-{signal}", scope=SCOPE,
                revision=REV, observed_at=NOW - timedelta(minutes=1), identity_id=BOT, signal=signal,
                result=result, evidence_digest=D, payload_digest=D)
    base.update(kw)
    return Observation(**base)


def full(access="pass", change="changed", journey="pass", **kw):
    return [obs("access", access, **kw), obs("revision_change", change, **kw), obs("user_journey", journey, **kw)]


def run(events, **kw):
    return evaluate(SCOPE, REV, events, NOW, expected_identity=BOT, **kw)


def has(decision, prefix):
    return any(r.startswith(prefix) for r in decision.reasons)


def ids(events):
    return tuple(sorted({InMemoryEvidenceStore.evidence_id(e) for e in events}, key=str))


def test_synthetic_changed_release_reaches_review_only():
    events = full()
    d = run(events)
    assert d.state is READY
    assert d.evidence_ids == ids(events)
    assert d.reasons[0] == "ready for human review; not an approval"
    assert d.expires_at == NOW - timedelta(minutes=1) + release.DEFAULT_MAX_AGE
    assert run(list(reversed(events))) == d  # order-independent


def test_old_healthy_no_change_trace_holds():
    old_trace = full(change="no_change", revision=OLD, run_id="run-3")
    d = run(old_trace)
    assert d.state is HOLD and has(d, "missing: no fresh access")
    same_rev = run(full(change="no_change"))
    assert same_rev.state is HOLD and has(same_rev, "no-change:")
    assert InMemoryEvidenceStore.evidence_id(full()[1]) in same_rev.evidence_ids


@pytest.mark.parametrize("missing", ["access", "revision_change", "user_journey"])
def test_each_required_signal_is_needed(missing):
    d = run([e for e in full() if e.signal != missing])
    assert d.state is HOLD and has(d, f"missing: no fresh {missing}")


@pytest.mark.parametrize("field,value", [("access", "fail"), ("journey", "fail"), ("change", "fail"),
                                         ("access", "skipped")])
def test_failed_or_unknown_result_holds(field, value):
    d = run(full(**{field: value}))
    assert d.state is HOLD and has(d, "failed:")


def test_wrong_identity_holds_even_with_valid_set():
    d = run(full() + [obs("access", "pass", identity_id="other-bot", event_id="evt-x")])
    assert d.state is HOLD and has(d, "identity mismatch:")
    assert run(full(identity_id="other-bot")).state is HOLD


@pytest.mark.parametrize("scope", [OTHER_TENANT, OTHER_PROJECT, OTHER_TARGET])
def test_wrong_scope_is_not_evidence(scope):
    d = run(full(scope=scope))
    assert d.state is HOLD and has(d, "missing:")
    mixed = run(full() + full(access="fail", scope=scope))  # foreign failures do not leak in
    assert mixed.state is READY and mixed.evidence_ids == ids(full())


def test_different_revision_holds():
    d = run(full(revision=OLD))
    assert d.state is HOLD and has(d, "missing:")


def test_stale_probe_holds_and_future_probe_holds():
    stale = run([obs("access", "pass", observed_at=NOW - timedelta(minutes=16))] + full()[1:])
    assert stale.state is HOLD and has(stale, "missing: no fresh access") and has(stale, "stale:")
    future = run(full() + [obs("user_journey", "pass", event_id="evt-f", observed_at=NOW + timedelta(minutes=1))])
    assert future.state is HOLD and has(future, "future:")
    assert run(full(observed_at=NOW + timedelta(seconds=30))).state is READY  # within skew


def test_later_retry_supersedes_older_failure():
    failed = full(access="fail", observed_at=NOW - timedelta(minutes=4))
    retry = full(attempt=2)
    d = run(failed + retry)
    assert d.state is READY and d.evidence_ids == ids(retry)
    assert has(d, "attempt 2 supersedes attempts [1]")


def test_retry_with_ambiguous_ordering_holds():
    failed = full(access="fail", observed_at=NOW - timedelta(minutes=1))
    retry = full(attempt=2, observed_at=NOW - timedelta(minutes=2))
    d = run(failed + retry)
    assert d.state is HOLD and has(d, "ambiguous: attempt 2")
    assert run(full(access="fail", observed_at=NOW - timedelta(minutes=1)) + full(attempt=2)).state is HOLD  # tie


def test_latest_attempt_failure_is_not_masked_by_earlier_pass():
    d = run(full(observed_at=NOW - timedelta(minutes=4)) + full(journey="fail", attempt=2))
    assert d.state is HOLD and has(d, "failed: user_journey")


def test_unrelated_runs_and_sources_are_not_stitched():
    stitched = [obs("access", "pass", run_id="run-A")] + full(run_id="run-B")[1:]
    assert has(run(stitched), "ambiguous: evidence spans 2")
    other_source = [obs("access", "pass", source="jenkins")] + full()[1:]
    assert run(other_source).state is HOLD


def test_conflicting_results_within_attempt_hold():
    d = run(full() + [obs("access", "fail", event_id="evt-access-2")])
    assert d.state is HOLD and has(d, "conflict: access")


def test_attempt_bound_to_two_revisions_holds():
    d = run(full() + [obs("access", "pass", revision=OLD, event_id="evt-old")])
    assert d.state is HOLD and has(d, "conflict: attempt github-actions/run-7#1")


def test_same_event_key_with_different_payload_holds():
    a = obs("access", "pass")
    b = dataclasses.replace(a, evidence_digest="sha256:" + "f" * 64)
    assert run([a, b] + full()[1:]).state is HOLD
    assert run([a, a] + full()[1:]).state is READY  # exact replay is harmless


def test_foreign_scope_is_dropped_before_dedupe_and_citations():
    a = obs("access", "fail", scope=OTHER_TENANT)
    b = dataclasses.replace(a, evidence_digest="sha256:" + "f" * 64)
    d = run(full() + [a, b, obs("canary", "x", scope=OTHER_TENANT, observed_at=NOW + timedelta(hours=1))])
    assert d.state is READY and d.evidence_ids == ids(full())
    assert not has(d, "conflict:") and not set(ids([a, b])) & set(d.evidence_ids)


def test_conflicting_payloads_fail_closed_regardless_of_arrival_order():
    a = obs("access", "pass")
    b = dataclasses.replace(a, result="fail")
    first, second = run([a, b] + full()[1:]), run([b] + full()[1:] + [a])
    assert first == second and first.state is HOLD
    assert has(first, "conflict: event") and has(first, "missing: no fresh access")
    assert not has(first, "failed:") and ids([a])[0] in first.evidence_ids


def test_stale_or_retargeted_higher_retry_never_revives_older_success():
    ok = full(observed_at=NOW - timedelta(minutes=2))
    stale_retry = run(ok + full(attempt=2, observed_at=NOW - timedelta(minutes=16)))
    assert stale_retry.state is HOLD and has(stale_retry, "ambiguous: attempt 2")
    stale_partial = run(full(observed_at=NOW - timedelta(minutes=10)) + full(attempt=2)[1:] +
                        [obs("access", "pass", attempt=2, observed_at=NOW - timedelta(minutes=16))])
    assert stale_partial.state is HOLD and has(stale_partial, "missing: no fresh access")
    retarget = run(full(observed_at=NOW - timedelta(minutes=4)) + full(attempt=2, revision=OLD))
    assert retarget.state is HOLD and has(retarget, "superseded: latest attempt 2")


def test_review_ready_expiry_is_strictly_after_now():
    edge = release.DEFAULT_MAX_AGE
    assert run(full(observed_at=NOW - edge)).state is HOLD  # would expire exactly at now
    d = run(full(observed_at=NOW - edge + timedelta(microseconds=1)))
    assert d.state is READY and d.expires_at > NOW


def test_unknown_signal_holds():
    d = run(full() + [obs("canary", "pass")])
    assert d.state is HOLD and has(d, "unknown signal 'canary'")


def test_hold_expires_immediately_and_is_stable():
    d = run([])
    assert d.state is HOLD and d.expires_at == NOW and d.evidence_ids == ()
    assert run([]) == d


def test_policy_digest_binds_identity_and_freshness():
    base = run(full()).policy_digest
    assert evaluate(SCOPE, REV, full(identity_id="x"), NOW, expected_identity="x").policy_digest != base
    assert run(full(), max_age=timedelta(minutes=5)).policy_digest != base


def test_review_ready_never_approves_or_dispatches():
    assert {f.name for f in dataclasses.fields(Decision)} == {
        "state", "reasons", "evidence_ids", "policy_digest", "expires_at", "scope", "revision",
        "failed_evidence_ids"}
    assert run(full()).failed_evidence_ids == ()


def test_failed_evidence_ids_name_only_accepted_failures():
    events = full(journey="fail")
    d = run(events + [events[2]])  # identical replay counts once
    assert d.state is HOLD and d.failed_evidence_ids == ids(events[2:])
    rejected = [obs("user_journey", "fail", event_id="evt-f", observed_at=NOW + timedelta(minutes=1)),
                obs("access", "denied", event_id="evt-x", identity_id="other-bot")]
    d = run(full() + rejected)  # cited but never accepted
    assert d.state is HOLD and set(ids(rejected)) <= set(d.evidence_ids) and d.failed_evidence_ids == ()
    d = run(events + [dataclasses.replace(events[0], result="fail")])  # conflict: fail closed, unattributed
    assert d.state is HOLD and d.failed_evidence_ids == ()
    assert {s.value for s in DecisionState} == {"HOLD", "REVIEW_READY"}
    assert not any(hasattr(release, n) for n in ("approve", "authorize", "dispatch"))


@pytest.mark.parametrize("kw", [{"now": datetime(2026, 1, 1, 12)}, {"expected_identity": ""},
                                {"expected_identity": " bot"}, {"max_age": timedelta(0)}])
def test_invalid_inputs_raise(kw):
    args = {"now": NOW, "expected_identity": BOT, **kw}
    now = args.pop("now")
    with pytest.raises(InvalidEvidence):
        evaluate(SCOPE, REV, full(), now, **args)


def test_non_observation_rejected():
    with pytest.raises(InvalidEvidence):
        run([{"signal": "access"}])
