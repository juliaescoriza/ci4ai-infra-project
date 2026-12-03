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
        string alert_reading_ids "in batch order"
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

## 3.3 Network flow and topology

### Local lab addresses

The Night Shift lab uses its own host ports so that it can coexist with the Phase 2 lab
(14566, 16550 and 18080).

| Endpoint | Host address (laptop) | Inside Docker / Kubernetes | Protocol |
| --- | --- | --- | --- |
| Night Shift HTTPS entry (ingress) | `127.0.0.1:8443` → node port 443 | Traefik Pod, `websecure` entry point | HTTPS (TLS 1.3) |
| Floci (S3, SQS, DynamoDB, Cognito) | `127.0.0.1:24566` | container port 4566; Service `floci:4566` in the cluster | HTTP (local emulator only) |
| Kubernetes API (admin only) | `127.0.0.1:26550` | node port 6443 | HTTPS + client certificate |
| Night Shift API | not published | Service `api:80` → Pod port 8080 | HTTP inside the cluster |
| Worker | no inbound port | outbound only, to `floci:4566` | HTTP |

### Network flow: batch submission and report lookup

```mermaid
flowchart LR
    subgraph LAPTOP ["Laptop (host loopback 127.0.0.1)"]
        CLI["Operator CLI / browser"]
        REV["Reviewer browser"]
    end
    subgraph DOCKER ["Docker network nightshift-net"]
        subgraph NODE ["k3s node container"]
            ING["Traefik ingress Pod<br/>:443 TLS termination"]
            APIS["Service api<br/>ClusterIP :80"]
            API["api Pod<br/>:8080"]
            WRK["worker Pod<br/>(no inbound port)"]
            FS["Service floci :4566<br/>EndpointSlice → Floci IP"]
        end
        FLOCI["Floci container :4566<br/>S3 · SQS · DynamoDB · Cognito"]
    end

    CLI -->|"① PUT /v1/teams/team-2/batches/multi-5<br/>HTTPS TCP 127.0.0.1:8443"| ING
    REV -->|"② GET .../multi-5/report<br/>HTTPS TCP 127.0.0.1:8443"| ING
    ING -->|"HTTP TCP 80"| APIS
    APIS -->|"HTTP TCP 8080"| API
    API -->|"HTTP TCP 4566<br/>S3 PutObject · DynamoDB · SQS SendMessage<br/>(② DynamoDB GetItem)"| FS
    WRK -->|"HTTP TCP 4566<br/>SQS ReceiveMessage · S3 GetObject · DynamoDB"| FS
    FS -->|"TCP 4566"| FLOCI
    CLI -.->|"sign-in (OIDC)<br/>HTTP TCP 127.0.0.1:24566"| FLOCI
```

All arrows point from the caller to the endpoint; the response returns on the same connection.

- **① Batch submission** follows the solid path from the operator to the API, and from the API to Floci.
  The worker reaches the queue and the stores later, **from inside**, through its own outbound
  connections.
- **② Report lookup** follows the same entry path and ends in a DynamoDB `GetItem`.

*Justification.* Only the ingress is published for application traffic. The API and the worker have no
host port, so the only way in from the laptop is through TLS on 8443. TLS terminates at the ingress
because the hop from the ingress to the API stays inside one node. The AWS design keeps that hop inside
private subnets.

**Same flow on AWS.**

| Hop | Port and protocol |
| --- | --- |
| Client → Application Load Balancer | HTTPS 443 (certificate from ACM) |
| Load balancer → API Pod IP | HTTP 8080, inside the private subnets |
| Pods → S3 and DynamoDB | HTTPS 443 through gateway VPC endpoints |
| Pods → SQS | HTTPS 443 through an interface VPC endpoint |
| Browser → Cognito hosted sign-in | HTTPS 443 on the public Internet |

### Network topology: local lab

```mermaid
flowchart TB
    INET(("Internet"))
    subgraph HOST ["Windows laptop · WSL2 · Docker Desktop"]
        LO["Host loopback 127.0.0.1<br/>PUBLIC ENTRY POINTS (laptop only):<br/>:8443 ingress · :24566 Floci · :26550 k8s API"]
        subgraph DNET ["Docker bridge network nightshift-net (172.x.0.0/16)"]
            FL["Floci container<br/>internal :4566"]
            subgraph K3S ["k3s node container (Docker IP on nightshift-net)"]
                subgraph PODNET ["Pod network 10.42.0.0/16 (flannel)"]
                    T["traefik Pod"]
                    A1["api Pod ×2"]
                    W1["worker Pod ×2"]
                end
                SVCNET["Service network 10.43.0.0/16<br/>INTERNAL: api:80 · floci:4566 · kube-dns:53"]
            end
        end
    end
    INET -.->|"image pulls only (outbound)"| HOST
    LO -->|"Docker port publish"| T
    LO -->|"Docker port publish"| FL
    T --> SVCNET
    A1 --> SVCNET
    W1 --> SVCNET
    SVCNET -->|"EndpointSlice"| FL
```

- **Public entry points:** the three loopback ports. They are reachable only from the laptop itself,
  because they are bound to `127.0.0.1`.
- **Internal endpoints:** Service IPs (`10.43.x.x`) and Pod IPs (`10.42.x.x`).
- **Internet:** used only outbound, to pull images. No inbound Internet traffic reaches the lab.

### Network topology: AWS

```mermaid
flowchart TB
    INET(("Internet"))
    COG["Amazon Cognito<br/>hosted sign-in (AWS public endpoint)"]
    subgraph REGION ["AWS region eu-west-1"]
        subgraph VPC ["VPC 10.0.0.0/16"]
            IGW["Internet gateway"]
            subgraph PUB ["Public subnets 10.0.0.0/24 · 10.0.1.0/24 (2 AZs)"]
                ALB["Application Load Balancer<br/>PUBLIC ENTRY :443"]
                NAT["NAT gateway"]
            end
            subgraph PRIV ["Private subnets 10.0.10.0/24 · 10.0.11.0/24 (2 AZs)"]
                subgraph EKS ["EKS managed node group · VPC CNI (Pods get VPC IPs)"]
                    PA["api Pods :8080"]
                    PW["worker Pods"]
                end
                VPE["VPC endpoints<br/>S3 + DynamoDB (gateway) · SQS + ECR (interface)"]
            end
        end
        S3[("S3 nightshift-evidence")]
        DDB[("DynamoDB nightshift<br/>+ nightshift-audit")]
        SQS[["SQS jobs + DLQ"]]
    end
    INET -->|"HTTPS 443"| IGW --> ALB
    INET -->|"HTTPS 443 sign-in"| COG
    ALB -->|"HTTP 8080 (target type ip)"| PA
    PA --> VPE
    PW --> VPE
    VPE --> S3
    VPE --> DDB
    VPE --> SQS
    PA -->|"JWKS fetch HTTPS 443 via NAT"| NAT --> IGW
```

*Justification.*

- **Two Availability Zones.** A single zone failure leaves one API Pod and one worker Pod running.
- **Pods only in private subnets.** Nothing reaches a Pod except through the load balancer.
- **VPC endpoints.** Evidence and records never cross the Internet, and the NAT gateway is used only for
  the few calls that need it (the Cognito signing keys).

## 3.4 Execution lifecycle

### Chosen runtime: worker as a Kubernetes Deployment

The worker is a **long-running queue consumer**, not a one-off task. It long-polls SQS, processes one
batch at a time and loops. A `Deployment` with 2 replicas fits this pattern:

- Kubernetes restarts a crashed container (`restartPolicy: Always`).
- If a Pod or node disappears, the ReplicaSet creates a replacement.
- During a rolling update, `maxUnavailable: 0` keeps at least 2 workers consuming.

A `Job` would fit a single finite batch but would need a controller to create one Job per message.
Lambda is the alternative runtime evaluated in section 4.

```mermaid
flowchart LR
    DEP["Deployment worker<br/>replicas: 2<br/>image: nightshift-worker:v1@sha256:…"] --> RS["ReplicaSet<br/>(one per image version)"]
    RS --> P1["Pod worker-a"]
    RS --> P2["Pod worker-b"]
    SA["ServiceAccount worker<br/>(workload identity)"] -.-> P1
    SA -.-> P2
    CM["ConfigMap worker-config<br/>queue URL · table names · bucket"] -.-> P1
    CM -.-> P2
    P1 -->|"poll / read / write"| EXT[("SQS · S3 · DynamoDB<br/>DURABLE STATE")]
    P2 --> EXT
```

### How a worker starts, finishes or is replaced

```mermaid
stateDiagram-v2
    [*] --> Pending : scheduled on a node
    Pending --> Running : image present, container started
    Running --> Ready : readiness probe passes (config loaded, queue reachable)
    Ready --> Ready : receive → process → commit → delete message
    Ready --> Terminating : SIGTERM (rollout, scale-in, node drain)
    Terminating --> [*] : current batch finished or grace period of 60 s ends
    Ready --> Failed : crash / OOM / liveness probe fails
    Failed --> Running : kubelet restarts the container
    Terminating --> Replaced : ReplicaSet creates a new Pod
    Replaced --> [*]
```

| Event | What happens to the batch | State that survives |
| --- | --- | --- |
| **Normal finish** of one batch | transaction committed, message deleted | report, status and audit in DynamoDB |
| **Graceful stop** (`SIGTERM`) | the worker stops receiving and finishes the current batch; grace period 60 s < visibility timeout 120 s | everything committed; no message is lost |
| **Crash** before commit | nothing committed; the message reappears after 120 s or after an operator retry | S3 evidence, `PROCESSING` status, the queued message |
| **Crash** after commit, before delete | the message reappears; the conditional transaction fails; the message is deleted | the single report |
| **Pod or node replaced** | a new Pod with the same image digest starts and polls the same queue | all durable state; nothing lives in the Pod |

**What does not survive.** The container filesystem and memory: the parsed readings and the counts. The
Pod is **stateless** by design (`readOnlyRootFilesystem: true`, no volumes), so losing it loses nothing
that cannot be recomputed from S3.

**Artifact version.** The manifest pins the image by digest and passes the same value to the worker as
`ARTIFACT_VERSION`. Every report therefore records exactly which build produced it.

### Deployment sketch

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: worker
spec:
  replicas: 2
  strategy:
    rollingUpdate: { maxUnavailable: 0, maxSurge: 1 }
  selector:
    matchLabels: { app: worker }
  template:
    metadata:
      labels: { app: worker }
    spec:
      serviceAccountName: worker          # workload identity (IRSA / Pod Identity on EKS)
      terminationGracePeriodSeconds: 60   # shorter than the SQS visibility timeout (120 s)
      containers:
        - name: worker
          image: nightshift-worker:v1@sha256:<digest>
          env:
            - name: ARTIFACT_VERSION
              value: "nightshift-worker:v1@sha256:<digest>"
            - name: RULE_VERSION
              value: "v1"
          envFrom:
            - configMapRef: { name: worker-config }
          readinessProbe:
            exec: { command: ["/app/worker", "--check-ready"] }
          livenessProbe:
            exec: { command: ["/app/worker", "--check-alive"] }
          resources:
            requests: { cpu: 100m, memory: 128Mi }
            limits: { memory: 256Mi }
          securityContext:
            readOnlyRootFilesystem: true
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            capabilities: { drop: [ALL] }
```

The API is deployed the same way (2 replicas), with a `ClusterIP` Service `api` and an Ingress for
`nightshift.local`.

### Alternative runtime and its Kubernetes equivalent

If the worker ran as an **AWS Lambda function with an SQS trigger** (the alternative in section 4):

| Lambda | Kubernetes equivalent |
| --- | --- |
| Function code package or container image | Container image pinned by digest |
| SQS event source mapping (polls and invokes) | Worker loop polling SQS |
| Concurrency scales with queue depth | Deployment scaled by KEDA on SQS queue length (`minReplicaCount: 0`) |
| Function timeout | `terminationGracePeriodSeconds` + visibility timeout |
| Execution role | ServiceAccount with workload identity |

The durable state and the conditional writes stay the same, so the single-result guarantee does not
depend on the runtime.

## 3.5 AWS services diagram

```mermaid
flowchart TB
    USER["Operator / reviewer / auditor<br/>(browser or CLI)"]
    subgraph IDENTITY ["Managed user accounts and hosted sign-in"]
        COG["Amazon Cognito<br/>user pool + hosted sign-in"]
    end
    subgraph EDGE ["Entry"]
        ACM["AWS Certificate Manager"]
        ALB["Application Load Balancer"]
    end
    subgraph COMPUTE ["Amazon EKS cluster"]
        API["api Deployment"]
        WRK["worker Deployment"]
    end
    ECR["Amazon ECR"]
    S3[("Amazon S3<br/>nightshift-evidence")]
    SQS[["Amazon SQS<br/>jobs + dead-letter queue"]]
    DDB[("Amazon DynamoDB<br/>nightshift · nightshift-audit")]
    IAM["IAM + EKS Pod Identity"]
    KMS["AWS KMS"]
    CW["Amazon CloudWatch"]

    USER -->|"OIDC sign-in, authorization code + PKCE"| COG
    COG -->|"ID token + access token (JWT)"| USER
    USER -->|"HTTPS PUT batch / GET report / PUT ack<br/>Authorization: Bearer"| ALB
    ACM -->|"server certificate"| ALB
    ALB -->|"HTTP 8080 forward"| API
    API -->|"GET JWKS (signing keys)"| COG
    API -->|"PutObject evidence"| S3
    API -->|"PutItem BATCH / ACK, GetItem REPORT, Query audit"| DDB
    API -->|"SendMessage job"| SQS
    SQS -->|"ReceiveMessage / DeleteMessage"| WRK
    WRK -->|"GetObject evidence"| S3
    WRK -->|"TransactWriteItems REPORT + status + event"| DDB
    ECR -->|"pull image by digest"| COMPUTE
    IAM -->|"temporary credentials per ServiceAccount"| COMPUTE
    KMS -->|"encryption keys"| S3
    KMS -->|"encryption keys"| DDB
    API -->|"logs, metrics"| CW
    WRK -->|"logs, metrics"| CW
    SQS -->|"DLQ depth alarm"| CW

    linkStyle 9 stroke:#d62728,stroke-width:3px
    linkStyle 10 stroke:#d62728,stroke-width:3px
    linkStyle 11 stroke:#d62728,stroke-width:3px
```

The three **red arrows** mark the operation compared locally and on AWS (see below).

| Service | Role and reason for choosing it |
| --- | --- |
| **Amazon Cognito** | Holds the managed user accounts and the hosted sign-in page and issues the OIDC/OAuth 2.0 tokens, so the API never handles passwords. |
| **AWS Certificate Manager** | Issues and renews the public TLS certificate of the load balancer automatically, so certificates never expire by accident. |
| **Application Load Balancer** | Is the single public HTTPS entry point: it terminates TLS and forwards requests to the API Pods in the private subnets. |
| **Amazon EKS** | Runs the API and the worker as the same Kubernetes Deployments used in the local k3s lab, so manifests and lifecycle behaviour carry over. |
| **Amazon ECR** | Stores the container images and serves them by immutable digest, which the reports record as `artifact_version`. |
| **Amazon S3** | Keeps each submitted batch as one immutable, content-addressed object, which is the auditor's original evidence, with a 1-year lifecycle rule. |
| **Amazon SQS** | Decouples submission from processing and redelivers a job if a worker stops; the dead-letter queue isolates jobs that keep failing. |
| **Amazon DynamoDB** | Stores batches, reports, acknowledgements and audit events with conditional writes and transactions, which guarantee a single result; TTL handles retention. |
| **IAM + EKS Pod Identity** | Gives each ServiceAccount short-lived, least-privilege credentials (for example, the worker cannot read the audit table), so no static keys exist. |
| **AWS KMS** | Encrypts the evidence and the tables at rest with keys whose use is itself logged. |
| **Amazon CloudWatch** | Collects logs and metrics and raises the dead-letter-queue and report-delay alarms for the platform team. |

### Operation compared locally and on AWS

The compared operation is **processing one 1,000-reading batch**, from the worker's `ReceiveMessage` to
the committed `TransactWriteItems` (the red arrows).

| | Local (k3s + Floci) | AWS (EKS + SQS + DynamoDB) |
| --- | --- | --- |
| Measured | time from receive to commit, from worker log timestamps | the same, plus CloudWatch metrics (`ApproximateAgeOfOldestMessage`, DynamoDB latency) |
| Expected | ~1 s, dominated by emulator overhead | under 1 s; the network hops stay inside the VPC endpoints |
| Also checked on AWS only | | IAM denies the worker access to the audit table; a stopped worker's message is redelivered after 120 s |

The output (the report) must be **identical** in both environments, because the rule and the artifact
digest are the same. Only the timing and the permission enforcement may differ.

## 3.6 Security

### One protected call across trust boundaries

The traced call is the reviewer's sign-off:
`PUT https://nightshift.local:8443/v1/teams/team-2/batches/multi-5/report/acknowledgement`.

```mermaid
sequenceDiagram
    autonumber
    box rgb(255,240,240) Untrusted: reviewer laptop / network
        actor R as Reviewer browser
    end
    box rgb(240,248,255) Identity provider trust zone
        participant IDP as Token issuer<br/>Cognito user pool (Floci locally)
    end
    box rgb(240,255,240) Night Shift cluster
        participant ING as HTTPS endpoint<br/>ingress nightshift.local:8443
        participant API as API (enforces permission)
        participant DB as DynamoDB
    end

    Note over R,ING: Trusted CA: "Night Shift Lab Root CA" installed in the reviewer's trust store
    R->>IDP: GET /oauth2/authorize (code + PKCE challenge)
    IDP-->>R: hosted sign-in page
    R->>IDP: username + password (to the issuer only)
    IDP-->>R: 302 to callback with authorization code
    R->>IDP: POST /oauth2/token (code + PKCE verifier)
    IDP-->>R: ID token + access token (signed JWT)
    R->>ING: TLS handshake: server presents nightshift.local certificate
    Note over R: verify chain to the trusted CA,<br/>validity dates, hostname = nightshift.local
    R->>ING: PUT .../report/acknowledgement<br/>Authorization: Bearer access token
    ING->>API: forward request (inside the cluster)
    API->>API: validate JWT: signature (JWKS), iss, client_id, token_use, exp, scope
    API->>API: check permission: role:reviewer AND team:team-2 → A7 allowed
    API->>DB: conditional PutItem ACK + ACKNOWLEDGE event
    API-->>R: 201 Created (or 200 on a repeated click)
```

| Element | In this design |
| --- | --- |
| Caller | reviewer browser (or operator CLI) |
| HTTPS endpoint | ingress at `https://nightshift.local:8443` (ALB on AWS) |
| Trusted CA | `Night Shift Lab Root CA` locally; a public CA through ACM on AWS |
| Token issuer | Cognito user pool: `http://127.0.0.1:24566/<pool_id>` locally, `https://cognito-idp.eu-west-1.amazonaws.com/<pool_id>` on AWS |
| Component that enforces the permission | the **API**. The ingress only terminates TLS; it never decides access |

### Server identity: a local HTTPS endpoint signed by our own CA

**Endpoint.** `https://nightshift.local:8443`. The laptop's hosts file maps `nightshift.local` to
`127.0.0.1`.

**Certificates.** The lab uses a two-level chain:

| Certificate | Subject | Validity | Key usage | Where the private key lives |
| --- | --- | --- | --- | --- |
| Root CA | `CN=Night Shift Lab Root CA` | 1 year | `keyCertSign`, `CA:TRUE` | `.lab/ca.key`, never in Git, never in the cluster |
| Server | `CN=nightshift.local`, **SAN `DNS:nightshift.local`** | 90 days | `serverAuth` | Kubernetes TLS Secret used by the ingress |

They would be created with OpenSSL. These commands are a design sketch; the lab keeps all outputs under
the ignored `.lab/` directory.

```bash
# Root CA (self-signed)
openssl req -x509 -newkey rsa:3072 -sha256 -days 365 -nodes \
  -keyout .lab/ca.key -out .lab/ca.crt -subj "/CN=Night Shift Lab Root CA" \
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"

# Server key and certificate signing request with the hostname as SAN
openssl req -newkey rsa:3072 -nodes -keyout .lab/server.key -out .lab/server.csr \
  -subj "/CN=nightshift.local" -addext "subjectAltName=DNS:nightshift.local"

# The CA signs the server certificate for 90 days
openssl x509 -req -in .lab/server.csr -CA .lab/ca.crt -CAkey .lab/ca.key -CAcreateserial \
  -days 90 -sha256 -copy_extensions copy -out .lab/server.crt \
  -extfile <(printf "extendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE")
```

**How the client verifies the server.** With `curl --cacert .lab/ca.crt https://nightshift.local:8443/...`,
or with the CA imported into the browser, the client checks three things during the handshake:

1. **Chain.** The server certificate's issuer is `Night Shift Lab Root CA`, and its signature verifies with
   the public key of the CA certificate that the client trusts. Possessing a certificate proves nothing;
   only the signature of a trusted CA does.
2. **Validity period.** The current time lies between `notBefore` and `notAfter`, for both the server and
   the CA certificate.
3. **Hostname.** The requested host `nightshift.local` matches a `DNS` entry in the certificate's Subject
   Alternative Name. Modern clients ignore the CN for this check.

If any check fails, the client aborts before sending the token. This is why an untrusted certificate never
receives a bearer token. Section 5 tests this with and without `--cacert`.

### User identity and access: OIDC sign-in and OAuth 2.0 token validation

**Sign-in (OpenID Connect, authorization code + PKCE).**

1. The browser (or the CLI through a loopback redirect) opens the issuer's `/oauth2/authorize` with
   `response_type=code`, the scopes `openid email nightshift/api` and a PKCE challenge.
2. The user signs in **at the issuer**, so the Night Shift API never sees a password.
3. The issuer redirects to the registered callback with a one-time authorization code.
4. The client exchanges the code plus the PKCE verifier at `/oauth2/token` for:
   - an **ID token**, which tells the client who signed in (OIDC),
   - an **access token**, which the API accepts (OAuth 2.0).

Users are created only by an administrator (invite-only pool). Each user belongs to one `role:*` group
and to the `team:*` groups in their scope.

**Where the API validates the access token.** On every request, in the API's authentication middleware,
before any handler runs:

| Check | Failing result |
| --- | --- |
| `Authorization: Bearer` header present | `401`, audit `DENIED / MISSING_TOKEN` |
| JWT signature valid with a key from the issuer's JWKS (`kid`), algorithm `RS256` only | `401` |
| `iss` = the configured pool issuer | `401` |
| `token_use` = `access` and `client_id` = the Night Shift client | `401` (an ID token is not accepted) |
| `exp` in the future (60 s clock-skew allowance) | `401` |
| `scope` contains `nightshift/api` | `403` |

The API caches the JWKS and refetches it when it meets an unknown `kid`, so key rotation works without a
restart.

> Local detail (the same one as in Phase 2): the issuer in the token is the **browser-visible** address
> `http://127.0.0.1:24566/<pool_id>`, but inside the cluster `127.0.0.1` is the Pod itself. The API
> therefore **compares** `iss` with the browser-visible value and **fetches** the JWKS through the
> Service `http://floci:4566/<pool_id>/.well-known/jwks.json`.

**Where the API checks permission.** Permission is checked after validation, in the handler's
authorization step, using the matrix in section 2.2:

```text
allowed = action ∈ actions_of(role from cognito:groups)
          AND team_id from the URL ∈ teams from cognito:groups   (operator, reviewer)
          OR role = auditor AND action is read-only
otherwise → 403 + audit DENIED (ROLE_NOT_ALLOWED or TEAM_OUT_OF_SCOPE)
```

For the traced call, the token has `role:reviewer` and `team:team-2`, and the URL names `team-2`, so
action A7 is allowed. The same token on `/teams/team-4/...` would get `403 TEAM_OUT_OF_SCOPE`. A night
operator's token would get `403 ROLE_NOT_ALLOWED` (the justified denial of section 2.2).

**Workload identity.** The worker and the API do not use passwords or static keys to reach the AWS
services. On AWS, EKS Pod Identity gives each ServiceAccount short-lived IAM credentials. Locally, Floci
accepts disposable test credentials stored in a Kubernetes Secret that is created from `.lab/` and never
committed.
