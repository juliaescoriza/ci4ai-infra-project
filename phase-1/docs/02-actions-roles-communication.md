# 2. Actions, roles and communication

## 2.0 Baseline components used in this section

Section 3 details the architecture. This section names only the components that callers talk to:

| Component | Local lab | AWS equivalent |
| --- | --- | --- |
| HTTPS entry point | k3s ingress at `https://nightshift.local:8443` | Application Load Balancer (HTTPS 443) |
| Night Shift API | Deployment `api` in k3s | Deployment on EKS |
| Identity provider (OIDC) | Cognito user pool emulated by Floci | Amazon Cognito user pool + hosted sign-in |
| Evidence store (raw batches) | S3 API emulated by Floci | Amazon S3 |
| Job queue | SQS API emulated by Floci | Amazon SQS |
| Records (batches, reports, acks, audit) | DynamoDB API emulated by Floci | Amazon DynamoDB |
| Worker | Deployment `worker` in k3s | Deployment on EKS |

*Justification.* Submission is **asynchronous**. The API stores the evidence, queues a job and answers
immediately; the unattended worker does the validation and classification. If the worker stops
overnight, the batch stays safely queued and the operator can retry it without resending data.

## 2.1 Roles

| Role | Who | Scope |
| --- | --- | --- |
| `night_operator` | Person on duty in a maintenance team | **Own team only** (group `team:<team_id>` in the token) |
| `worker` | Unattended processing service (workload identity, no human) | All batches, but only the processing actions |
| `reviewer` | Morning reviewer | **Assigned teams** (one `team:<team_id>` group per team) |
| `auditor` | Investigates disputed sign-offs | **All teams, read-only** |
| `system` | API and worker components | Writes audit events; not a person and cannot sign in |

Roles and team scope travel in the access token's `cognito:groups` claim. For example, a reviewer of teams 2 and 3
carries `role:reviewer`, `team:team-2` and `team:team-3` (section 3.6).

## 2.2 Role–action matrix

✅ = allowed, ❌ = denied. The scope column states which team or batch an allowed permission covers.

| # | Action | Operator | Worker | Reviewer | Auditor | Scope of an allowed permission |
| --- | --- | --- | --- | --- | --- | --- |
| A1 | Submit batch | ✅ | ❌ | ❌ | ❌ | Operator: only `team_id` = own team |
| A2 | View batch status / diagnostic | ✅ | ❌ | ✅ | ✅ | Operator: own team · Reviewer: assigned teams · Auditor: all |
| A3 | Retry batch | ✅ | ❌ | ❌ | ❌ | Operator: own team, only if the batch is not yet published |
| A4 | Validate and classify batch | ❌ | ✅ | ❌ | ❌ | Worker: the batch named in the queued job |
| A5 | Publish report | ❌ | ✅ | ❌ | ❌ | Worker: only a report for a batch it has validated |
| A6 | Read report and alert list | ✅ | ❌ | ✅ | ✅ | Operator: own team · Reviewer: assigned teams · Auditor: all |
| A7 | Acknowledge (sign off) report | ❌ | ❌ | ✅ | ❌ | Reviewer: published reports of assigned teams |
| A8 | Read audit history | ❌ | ❌ | ❌ | ✅ | Auditor: all teams |
| A9 | Write audit event | ❌ | ❌ | ❌ | ❌ | `system` only (no human role) |
| A10 | Modify or delete evidence, report or audit event | ❌ | ❌ | ❌ | ❌ | Nobody; records are immutable until retention expiry |

### Justified denial: the night operator cannot acknowledge a report (A7)

The operator produced the data. If the same person could also sign off the report, nobody independent
would have read the alerts before handover. Denying A7 to the operator enforces **separation of
duties** (the four-eyes principle). It also gives the auditor a meaningful sign-off, because the
acknowledgement always comes from a different person than the submission.

Other denials follow the principle of **least privilege**. For example, the worker cannot read reports
through the API (it never needs to), and the auditor cannot sign off, because an investigator must not
change the evidence they investigate.

## 2.3 Interfaces

All human calls go through `https://nightshift.local:8443` (TLS) with an OAuth 2.0 bearer access token.
Worker calls use the AWS APIs over HTTPS, signed with the worker's workload identity (SigV4).

| # | Caller | Input | Receiving endpoint | Protocol | Response / completion signal | Caller waits? |
| --- | --- | --- | --- | --- | --- | --- |
| A1 | Operator (CLI or browser) | Batch JSON | `PUT /v1/teams/{team}/batches/{batch}` on API | HTTPS, Bearer token | `202 Accepted` + status URL (new) · `200 OK` (same hash, retry) · `409 Conflict` (different content) · `401` / `403` | **No.** Waits only for acceptance, not processing |
| A2 | Operator / reviewer / auditor | Team, batch | `GET /v1/teams/{team}/batches/{batch}` | HTTPS, Bearer | `200` with `QUEUED` · `PROCESSING` · `PUBLISHED` · `REJECTED` (+ diagnostic) | Yes (short read); the operator polls it |
| A3 | Operator | Team, batch | `POST /v1/teams/{team}/batches/{batch}/retry` | HTTPS, Bearer | `202` job queued again · `200` already published (no-op) · `404` unknown batch | **No** |
| A4 | Worker | Queue message `{team, batch, input_sha256}` + stored batch | SQS `ReceiveMessage` (long poll); S3 `GetObject` | HTTPS, SigV4 | Message received; object returned | Yes (long poll up to 20 s) |
| A5 | Worker | Report record | DynamoDB conditional `PutItem`, then SQS `DeleteMessage` | HTTPS, SigV4 | Write succeeds once (`attribute_not_exists`); batch status becomes `PUBLISHED`; message deleted | Yes |
| A6 | Operator / reviewer / auditor | Team, batch | `GET /v1/teams/{team}/batches/{batch}/report` | HTTPS, Bearer | `200` report · `404` while not published | Yes |
| A7 | Reviewer | Team, batch | `PUT /v1/teams/{team}/batches/{batch}/report/acknowledgement` | HTTPS, Bearer | `201 Created` (first) · `200 OK` (repeat, same ack returned) · `409` report not published | Yes |
| A8 | Auditor | Team, optional batch | `GET /v1/audit?team={team}&batch={batch}` | HTTPS, Bearer | `200` list of audit events in time order | Yes |
| A9 | API / worker | Audit event | DynamoDB conditional `PutItem` on the audit table | HTTPS, SigV4 | Write succeeds; never updated or deleted | Yes (the action completes only after its event is written) |

*Design choices.*

- **`PUT` for submission and acknowledgement.** The client names the resource (`team`, `batch`), and
  repeating the same `PUT` must not create a second batch or a second sign-off, which is exactly the
  idempotent meaning of HTTP `PUT`.
- **`202 Accepted` for submission.** Processing is asynchronous, so the API confirms that the batch is
  stored and queued, and the status URL tells the operator when the report is published.
- **Audit write before success.** If an audit event cannot be written, the action fails. An action
  without its event would leave the auditor with a gap.

## 2.4 Audit trail

**Writer.** Only the `system` (the API and worker components) writes audit events. Their workload
identities may only insert new items (conditional `PutItem`); no identity may update or delete them.
Human roles can never write events.

**Recorded actions.**

| Action | When it is recorded |
| --- | --- |
| `SUBMIT` | every submission: accepted, retry of the same content, conflict, rejected |
| `RETRY` | every retry request |
| `VALIDATE_REJECT` | worker rejects a malformed batch (diagnostic summary, no readings) |
| `PUBLISH` | worker publishes a report |
| `ACKNOWLEDGE` | first sign-off and every repeated sign-off attempt |
| `DENIED` | any `401` (missing or invalid token) or `403` (role or team scope) |

**Event fields.**

| Field | Example |
| --- | --- |
| `event_id` | ULID, time-sortable and unique |
| `occurred_at` | `2026-12-04T05:42:10Z` (UTC) |
| `team_id` | `team-2` |
| `actor` | user subject (`sub`) + role, or `system:worker`; `anonymous` when there is no valid token |
| `action` | `ACKNOWLEDGE` |
| `target` | `team-2/multi-5` (batch) or `team-2/multi-5/report` |
| `outcome` | `SUCCESS` · `REJECTED` · `CONFLICT` · `DENIED` · `NO_CHANGE` |
| `reason` | short code, e.g. `ROLE_NOT_ALLOWED`, `TEAM_OUT_OF_SCOPE`, `NEGATIVE_VALUE` |
| `request_id` | correlates the API request with its log lines |
| `input_sha256` | hash of the batch, links the event to the stored evidence |
| `artifact_version` | worker image digest (for `PUBLISH` and `VALIDATE_REJECT`) |

**Never recorded.** Passwords, tokens, authorization codes, cookies, client secrets and raw readings.
The `input_sha256` lets the auditor reach the original batch in the evidence store without copying the
readings into the audit trail.

**Retention.** Audit events are kept for **2 years** (section 1.6), longer than the evidence they refer to,
then removed automatically by a time-to-live attribute.

**What the auditor sees.** For one team and batch, the auditor sees the time-ordered history of every
submission, retry, rejection, publication, sign-off and denied attempt. Through `input_sha256`, the
auditor can also open the original batch payload.
