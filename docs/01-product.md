# 01 · Product decision and outcomes

## Problem to solve

A platform engineer may see a healthy application while a deployment identity is broken, a release is incomplete or a user journey is failing. A reviewer has to reconstruct events from several tools. The initial buyer hypothesis is an engineering leader at a SaaS company using multiple delivery tools whose team spends material time making these decisions.

## Desired behavior

1. A platform owner enrolls a project and its operations repository, chooses eligible providers and environment boundaries, and authorizes evidence-only access.
2. The on-call engineer selects a release. A timeline joins the source revision, original CI attempts, identity, artifact, target, checks, incident and approvals. The first screen answers what failed, who can act, what is missing and why the next step is held.
3. Havcon compares the requested release to observed state and proposes the smallest change, a verification procedure and a rollback. The operator can inspect the underlying source for every claim.
4. An independent reviewer evaluates the exact revision. A human outside the proposing identity approves the scoped action. An approved external pipeline applies the saved plan. A revised plan invalidates earlier approval.
5. Havcon verifies the failed step under the intended identity and the user journey under representative traffic. A hold stays in force for missing, stale, contradictory or insufficient evidence. A successful test can make a release eligible for human review. Only authorized humans resume production.
6. Outcomes, costs, time and corrections are retained according to customer policy. On the next relevant request, the engineer sees the prior lesson, source and applicability. Controls still apply when learning is disabled.

## Success measures

| Measure | Pilot target | How to test |
|---|---|---|
| Correct decision | Zero unsafe resume recommendations in the evaluation set | Independent SRE adjudicates at least ten matched cases including stale, missing and contradictory evidence. Publish the denominator. |
| Decision time | At least 30% lower median time than the existing process | Measure first visible failure to first correct decision with the same incident inputs. Track false holds separately. |
| Trustworthy history | Each completed eligible attempt recorded once, with evidence provenance | Replay, race and reorder deliveries. Verify unrelated projects see no records or prompts. |
| Adoption | Two teams repeat use and accept paid continuation | Verify customer-initiated use and actual commitments. Review retention after 90 days. |

Targets are hypotheses. A ten-case evaluation cannot establish a safety guarantee.

## User interface

The first Havcon UI has a project selector, release timeline, evidence links, hold reason, proposed response and approval status. Show current identity, target environment and immutable revision at the decision point. Avoid presenting a proposed change as an applied one.

Later views cover portfolio health, factory and worktrees, inventory and drift, AI runner availability and quota, incidents and after-action reviews, cost per successful run, approvals and audit, identity administration, data export and sharing controls. Deep-link to Jenkins, Argo CD, Grafana and identity administration. No duplicate operations portal is required.

## MVP boundaries

Do not require users to migrate CI, install a dedicated cluster, grant production writes, train a model or contribute data to trial the read-only workflow. Defer full provider parity, large dashboards, unattended production changes, commercial SLA promises and the game pilot. Community users retain private learning and core safety controls.
