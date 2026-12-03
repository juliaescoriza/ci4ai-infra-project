# 3. Architecture design and diagrams

Diagrams are written in Mermaid so that GitHub renders them and Git versions them with the text.
Component names follow section 2.0.

## 3.1 Data flow and database design

### One reading from submission to publication or rejection

Reading `r2` (8.0) of `team-2` / `multi-5` travels inside its batch. Readings are never processed
one by one, because validation is all-or-nothing (section 1.3).

```mermaid
flowchart TD
    OP["Night operator<br/>PUT /v1/teams/team-2/batches/multi-5"] --> API
    subgraph API_box ["API (synchronous part)"]
        API["1. Check token, role and team scope<br/>2. Check size ≤ 1 MiB and parse JSON<br/>3. input_sha256 = SHA-256(body)"]
    end
    API -->|"4. PutObject (If-None-Match)"| S3[("S3 evidence<br/>evidence/team-2/multi-5/&lt;sha&gt;.json")]
    API -->|"5. conditional PutItem BATCH<br/>status = QUEUED"| DDB[("DynamoDB<br/>nightshift")]
    API -->|"6. SendMessage {team, batch, sha}"| Q[["SQS jobs"]]
    API -->|"PutItem SUBMIT event"| AUD[("DynamoDB<br/>nightshift-audit")]
    API -->|"7. 202 Accepted + status URL"| OP

    Q -->|"ReceiveMessage"| W
    S3 -->|"GetObject"| W
    subgraph W_box ["Worker (asynchronous part)"]
        W["8. Validate every reading<br/>(unique reading_id, number, finite, ≥ 0)"]
        W --> V{"All valid?"}
        V -->|"yes"| C["9. Apply rule v1<br/>r2: 8.0 ≥ 8.0 → alert"]
    end
    C -->|"10a. TransactWriteItems<br/>REPORT + status PUBLISHED + PUBLISH event"| DDB
    V -->|"no"| R["10b. status REJECTED + diagnostic<br/>+ VALIDATE_REJECT event"]
    R --> DDB
    C -.->|"11. DeleteMessage after commit"| Q
```

**What survives a worker restart.**

| State | Where | Survives restart? | Why it matters |
| --- | --- | --- | --- |
| Original batch (the readings) | S3 object | ✅ | The worker can read it again; it is the auditor's evidence |
| Batch record and status | DynamoDB | ✅ | Shows `QUEUED`/`PROCESSING`, so the operator knows to retry |
| Job message | SQS | ✅ | Becomes visible again after the visibility timeout if not deleted |
| Report, acknowledgement, audit events | DynamoDB | ✅ | Only written as committed items |
| Parsed readings and counts | Worker memory | ❌ | Not needed: the rule is deterministic, so recomputing gives the same result |

### Data model

```mermaid
erDiagram
    TEAM ||--o{ BATCH : submits
    BATCH ||--|{ READING : contains
    BATCH ||--o| REPORT : "produces at most one"
    REPORT ||--o| ACKNOWLEDGEMENT : "receives at most one"
    BATCH ||--o{ AUDIT_EVENT : "is traced by"

    TEAM {
        string team_id PK
        string name
    }
    BATCH {
        string team_id PK "part of composite key"
        string batch_id PK "part of composite key"
        string input_sha256 "hash of first accepted body"
        string status "QUEUED PROCESSING PUBLISHED REJECTED"
        string evidence_key "S3 object key"
        string submitted_by
        string submitted_at
        string diagnostic "only if REJECTED"
    }
    READING {
        string team_id PK "from batch"
        string batch_id PK "from batch"
        string reading_id PK "unique within batch"
        float vibration_mm_s ">= 0"
    }
    REPORT {
        string team_id PK
        string batch_id PK
        string rule_version "v1"
        string artifact_version "tag and image digest"
        int normal_count
        int alert_count
        string alert_reading_ids "sorted list"
        string input_sha256 FK "links to BATCH"
        string published_at
    }
    ACKNOWLEDGEMENT {
        string team_id PK
        string batch_id PK
        string reviewer_sub
        string acknowledged_at
    }
    AUDIT_EVENT {
        string event_id PK "ULID"
        string team_id FK
        string target "team/batch or team/batch/report"
        string occurred_at
        string actor
        string action
        string outcome
        string reason
        string request_id
        string input_sha256
    }
```

### Mapping to the chosen stores

| Entity | Store | Key / location |
| --- | --- | --- |
| TEAM | DynamoDB table `nightshift` | `PK = TEAM#team-2`, `SK = META` |
| BATCH | DynamoDB table `nightshift` | `PK = TEAM#team-2#BATCH#multi-5`, `SK = BATCH`; GSI1 `GSI1PK = TEAM#team-2`, `GSI1SK = submitted_at` |
| REPORT | DynamoDB table `nightshift` | same `PK`, `SK = REPORT` |
| ACKNOWLEDGEMENT | DynamoDB table `nightshift` | same `PK`, `SK = ACK` |
| READING | S3 bucket `nightshift-evidence` | elements of the `readings` array in `evidence/team-2/multi-5/<input_sha256>.json` |
| AUDIT_EVENT | DynamoDB table `nightshift-audit` | `PK = TEAM#team-2#BATCH#multi-5`, `SK = EVT#<ULID>`; GSI1 `GSI1PK = TEAM#team-2`, `GSI1SK = <ULID>`; TTL attribute = 2 years |

*Justification.*

- **Batch, report and acknowledgement share a partition key.** One `Query` on
  `PK = TEAM#team-2#BATCH#multi-5` returns the batch, its report and its sign-off together. Because
  `team_id` is part of the key, `team-1/multi-5` and `team-2/multi-5` can never collide.
- **Readings stay in S3, not as 100,000 DynamoDB items per shift.** Readings are never queried one by
  one: the report already lists the alert IDs. Storing the batch as one immutable object also keeps the
  original evidence exactly as it was submitted.
- **The audit trail is a separate table.** It has a different retention (2 years instead of 1) and a
  different permission. The API and worker may only insert items into it, and only the auditor may read
  it.
- **The evidence key contains the hash.** A conflicting resubmission has a different hash, so it is
  stored as a separate object and never overwrites the first one. The auditor sees both.

### How a reader finds one team's report and its history

- **Report.** `GetItem(PK = TEAM#team-2#BATCH#multi-5, SK = REPORT)`. The API runs this only after
  checking that the caller's team scope includes `team-2`.
- **Event history of the batch.** `Query nightshift-audit` on `PK = TEAM#team-2#BATCH#multi-5`. Results
  are sorted by `SK` and therefore by time, because ULIDs sort by creation time.
- **All events of a team.** `Query` GSI1 on `GSI1PK = TEAM#team-2`.

### How keys and write rules preserve a single result on retry

| Write | Condition | Effect on a retry or duplicate |
| --- | --- | --- |
| Evidence `PutObject` | `If-None-Match: *` | The same body maps to the same key and cannot be overwritten |
| `BATCH` item | `attribute_not_exists(PK)` | The first submission wins. Same hash → `200`, different hash → `409` |
| `REPORT` item (in a transaction) | `attribute_not_exists(PK)` | A second worker run cannot create a second report; the transaction is cancelled |
| `ACK` item | `attribute_not_exists(PK)` | A second click returns the existing acknowledgement |
| Audit items | `attribute_not_exists(PK)` on a fresh ULID | Insert only, never updated |

## 3.2 Processing sequence

### When a report becomes visible

The report becomes visible at the instant the worker's `TransactWriteItems` commits. That single
transaction writes three things together, or none of them:

- the `REPORT` item,
- the `BATCH` status change to `PUBLISHED`,
- the `PUBLISH` audit event.

Before the commit, `GET .../report` answers `404` and the status is `QUEUED` or `PROCESSING`. After it,
the report is complete. A half-written report can never be read.

```mermaid
stateDiagram-v2
    [*] --> QUEUED : PUT accepted (202)
    QUEUED --> PROCESSING : worker receives job
    PROCESSING --> PUBLISHED : transaction commits
    PROCESSING --> REJECTED : validation fails
    PROCESSING --> PROCESSING : worker stops, job redelivered or operator retry
    PUBLISHED --> [*]
    REJECTED --> [*]
```

### Successful run

```mermaid
sequenceDiagram
    autonumber
    actor OP as Night operator
    participant API
    participant S3 as S3 evidence
    participant DB as DynamoDB
    participant Q as SQS jobs
    participant W as Worker

    OP->>API: PUT /v1/teams/team-2/batches/multi-5 (Bearer token)
    API->>S3: PutObject evidence/.../<sha>.json
    API->>DB: PutItem BATCH (QUEUED) + SUBMIT event
    API->>Q: SendMessage {team-2, multi-5, sha}
    API-->>OP: 202 Accepted + status URL
    W->>Q: ReceiveMessage (long poll)
    Q-->>W: job (hidden for 120 s)
    W->>DB: UpdateItem status = PROCESSING
    W->>S3: GetObject
    S3-->>W: batch JSON
    W->>W: validate, apply rule v1
    W->>DB: TransactWriteItems REPORT + PUBLISHED + PUBLISH event
    Note over DB: Report becomes visible here
    W->>Q: DeleteMessage
    OP->>API: GET .../batches/multi-5
    API-->>OP: 200 PUBLISHED
```

### Interruption before publication and retry

The worker stops after reading the batch (step 9) and before the transaction. Nothing was committed, so
the batch stays `PROCESSING` and no report exists.

```mermaid
sequenceDiagram
    autonumber
    actor OP as Night operator
    participant API
    participant DB as DynamoDB
    participant Q as SQS jobs
    participant W1 as Worker (old Pod)
    participant W2 as Worker (replacement Pod)

    W1->>Q: ReceiveMessage
    W1->>DB: UpdateItem status = PROCESSING
    Note over W1: Pod stops before TransactWriteItems
    OP->>API: GET .../batches/multi-5
    API-->>OP: 200 PROCESSING (no report)
    OP->>API: POST .../batches/multi-5/retry
    API->>DB: PutItem RETRY event
    API->>Q: SendMessage {team-2, multi-5, sha}
    API-->>OP: 202 Accepted
    rect rgb(235, 245, 255)
    Note over W2,Q: Repeated step: receive, read evidence, validate, classify, conditional commit
    W2->>Q: ReceiveMessage
    W2->>DB: TransactWriteItems REPORT + PUBLISHED + PUBLISH event
    W2->>Q: DeleteMessage
    end
    Note over Q,W2: The original message also reappears after its timeout. Its transaction fails<br/>(REPORT already exists), so the worker only deletes it: still one report.
```

*Justification of the retry design.*

- **Visibility timeout of 120 s.** One batch of 1,000 readings takes well under a second, so 120 s
  comfortably covers normal processing. It also lets a stopped job reappear long before the 5-minute
  report objective.
- **The operator retry only re-queues the job.** It does not resend data. The evidence is already in S3
  and is identified by `input_sha256`, so the retried run processes exactly the same input.
- **Duplicates are harmless.** If both the redelivered message and the retry are processed, the
  conditional transaction lets only the first one publish. The second detects that the report exists
  and simply deletes its message.
- **Dead-letter queue.** After 3 failed receives a message moves to a dead-letter queue. That raises an
  alarm for the platform team, and the operator retry can still re-queue the batch.
