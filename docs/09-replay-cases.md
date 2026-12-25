# 09 · Offline release replay acceptance cases

Use the four deployment attempts documented in the Havcon audit. The wider import contained 32 workflow attempts. Only four belong to this release trace. Use synthetic identifiers, a fixed clock and in-memory fixtures in tests/test_replay.py. Keep the network, credentials, AI providers and live storage unavailable.

## Historical fixture

Use one synthetic tenant, repository, workflow and release target throughout. A and B are distinct workflow runs. B retains its original source revision across retries. The administrator bootstrap and permission repair are contextual events and do not increment the attempt count.

| Order | Run | Attempt | Input observation | Expected recorded outcome |
|---|---|---|---|---|
| 1 | A | 1 | Provider verification lacks the Linux checksum | Failure during planning. Apply never started. |
| 2 | B | 1 | Release identity lacks permission to create the service | Failure during creation. |
| 3 | B | 2 | Service probe succeeds after administrator bootstrap. Release identity cannot read the service. | Failure during refresh. Retain the successful probe separately. |
| 4 | B | 3 | Original release identity reconciles successfully after the access repair. Readiness passes. | Success with zero additions, changes or deletions. Service update capability remains untested. |

## First slice · replay

| Test input | Observable result |
|---|---|
| Ordered fixture | Four distinct attempts, three failures and one success. Preserve both access failures and their different stages. |
| Replay the same fixture twice | The second pass adds zero attempts. Counts, stage outcomes and ordering remain identical. |
| Deliver B3 before B2, then repeat B2 | B3 remains the latest attempt for B. Both earlier failures remain visible. |
| Omit B3 and supply only a fresh healthy probe | Three failed attempts remain. No successful workflow outcome is inferred. |
| Change B2 to success under the same event identity | Flag a conflict without overwriting the original failure or counting a new attempt. |

Accept the replay only if each assertion passes offline. Changing the deduplication key to omit the attempt number must break the four-attempt test. This slice produces history only. No authorization, reward updates or release actions are permitted.

## Later slices · evidence and decision

| Synthetic variation | Expected behavior |
|---|---|
| Invalid signature or altered digest | Evidence ingestion rejects the event before persistence. |
| Healthy service but no successful retry under the release identity | HOLD for missing deployment evidence. An administrator result cannot substitute. |
| Successful retry but stale probe, different project or mismatched artifact | HOLD for each variation independently. Exclude unrelated records. |
| B3 alone offered as proof of a new image rollout | HOLD because unchanged infrastructure cannot prove a changed revision. |
| Fresh signed evidence for a verified revision change, authorized identity, matching artifact and passing user journey | REVIEW_READY with supporting evidence IDs. Human approval remains a separate step. |
