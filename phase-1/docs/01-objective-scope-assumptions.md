# 1. Objective, scope and assumptions

## 1.1 Objective

Night Shift turns the vibration readings that each maintenance team submits at the end of a shift into a
**trustworthy batch report** that:

- the **night operator** checks before handover,
- the **morning reviewer** reads and signs off (acknowledges), and
- an **auditor** can later trace, including every successful and rejected attempt.

The infrastructure must deliver exactly one correct report per accepted batch, survive a worker failure
through an operator retry, and keep the original evidence intact.

## 1.2 Who needs the report and by when

| Consumer | Uses the report to… | Needs it by |
| --- | --- | --- |
| Night operator (one per team) | confirm the batch was processed before leaving | within 5 minutes of submission |
| Morning reviewer | read the alerts and sign off | before the 07:00 handover |
| Auditor | investigate a disputed sign-off | any time within the retention period |

**Assumed schedule.** The night shift ends at 06:00 and the morning handover starts at 07:00.

- **Hard deadline:** every accepted batch of the shift has a published report before **07:00**.
- **Per-report objective:** a report is visible **less than 5 minutes after submission**.

*Justification.* The design workload is small: 100 batches × 1,000 readings = 100,000 readings, about
4.5 MB of JSON (`08-multi-100000.json`). Classifying them takes seconds, so processing time is not the
constraint. The 5-minute objective exists so that, if the worker stops overnight, the operator notices
and retries long before 07:00.

## 1.3 What counts as a valid batch

A batch is identified by the pair **(`team_id`, `batch_id`)**. Two teams may use the same `batch_id`
(for example `multi-5` in `04-multi-5.json`), so `batch_id` alone is never a key.

A batch is valid when **all** of the following hold:

1. `team_id` is a non-empty string and equals the team of the authenticated caller.
2. `batch_id` is a non-empty string, and both IDs in the body equal the ones in the request path.
3. `readings` is a non-empty array of at most 10,000 readings (10× the design batch size; the request
   body is limited to 1 MiB).
4. Every reading has a non-empty string `reading_id` that is **unique within the batch**.
5. Every `vibration_mm_s` is a JSON number that is finite and **≥ 0**. Strings, booleans, `null`,
   `NaN`, infinities and negative values are invalid.

**All-or-nothing validation.** If any reading is invalid, the whole batch is rejected with a diagnostic
that names the failing `reading_id` (or array position) and the rule it broke. A rejected batch produces
**no successful report**.

*Justification.* The handout states that the worker "validates the whole batch" and that a malformed
batch must produce "a diagnostic and no successful report". A partial report would show the reviewer
alert counts computed from incomplete data.

## 1.4 Resubmissions and retries

The first accepted content for a (`team_id`, `batch_id`) is fixed. The system stores the SHA-256 hash
of the exact request body (`input_sha256`). An operator can compute the same value locally with
`sha256sum batch.json` and compare it with the report.

| Resubmission | Outcome |
| --- | --- |
| Same key, **same content hash** | Treated as a **retry**: no new report; the existing report (or the in-progress job) is returned |
| Same key, **different content** | Rejected as a **conflict**; nothing is overwritten; a denied/conflict audit event is written |

*Justification.* Replaying a batch must "preserve its result and the report count", and the auditor needs
"the original evidence intact". Overwriting a batch would destroy that evidence.

## 1.5 What counts as a complete result

A report is complete when it contains:

| Field | Meaning |
| --- | --- |
| `team_id`, `batch_id` | identify the batch |
| `rule_version` | `v1`: `vibration_mm_s ≥ 8.0` → `alert`, otherwise `normal` |
| `artifact_version` | tag **and immutable image digest** of the worker that produced it |
| `normal_count`, `alert_count` | label counts |
| `alert_reading_ids` | IDs of the alert readings, in the order they appear in the batch |
| `input_sha256` | hash of the batch it was computed from |
| `published_at` | publication time |

**Invariant:** `normal_count + alert_count` = number of readings in the batch.

**Visibility rule.** A report becomes visible only once it is complete; publication is a single atomic
write. Nobody can read a half-written report.

*Justification.* A tag such as `v1` can be moved to another image; a digest cannot. Recording the digest
lets an operator rerun exactly the artifact that produced a disputed report (reproducibility).

**Acceptance example.** For `team-1` / `shift-01` with `r1` = 7.9, `r2` = 8.0 and `r3` = 8.1, a complete
report shows `normal_count = 1`, `alert_count = 2` and `alert_reading_ids = ["r2", "r3"]`.

## 1.6 Retention

| Data | Retention | Reason |
| --- | --- | --- |
| Original batch payloads (accepted **and** rejected) | 1 year | evidence for disputes |
| Reports and acknowledgements | 1 year | review cycle and disputes |
| Audit events | 2 years | must outlive the evidence, so late disputes can still be traced |
| Technical worker logs | 30 days | debugging only; contain no readings, credentials or tokens |

## 1.7 Local work, AWS checks and operators

**Local.** The whole system (API, worker, storage and sign-in) runs on one laptop in a lab like Phase 2:
Docker, Floci emulating the AWS APIs and a k3s Kubernetes node. All acceptance cases in section 5 run
here, at no cost.

**What I would check on AWS.** I would check the behaviour that an emulator does not reproduce faithfully:

- real IAM permissions (least privilege for the worker and the API),
- message redelivery to a replacement worker after a failure,
- the end-to-end time to process one 1,000-reading batch. This is the operation compared locally and on
  AWS in section 3.5.

**Who operates each part.**

| Part | Operated by |
| --- | --- |
| Cluster, storage, identity provider, deployments | Platform team (project owner) |
| Submissions and retries for a team | That team's night operator |
| Validation, classification, publication | Unattended worker |
| Sign-off | Morning reviewer |
| Investigation (read-only) | Auditor |

## 1.8 Out of scope

- Rules other than `v1`, and changing the threshold.
- Real-time streaming of readings during the shift.
- Production deployment on AWS: AWS is used only for the checks listed in 1.7.
