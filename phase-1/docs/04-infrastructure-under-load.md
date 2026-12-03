# 4. Infrastructure under different loads

This is a design exercise based on estimates. Costs are approximate AWS on-demand list prices for
`eu-west-1` and should be rechecked in the AWS Pricing Calculator before any real deployment.

## 4.1 Measured and assumed inputs

| Input | Value | Source |
| --- | --- | --- |
| Batch size (fixed) | 1,000 readings ≈ **46 KB** of JSON | measured: `08-multi-100000.json` is 4.6 MB for 100 batches |
| CPU to validate and classify one batch | **≈ 0.7 ms** | measured: Python, 200 repetitions on the first batch of the fixture |
| Worker time per batch, including I/O | **≈ 0.15 s** | estimate: S3 `GetObject` + DynamoDB transaction + SQS calls, about 20–50 ms each |
| DynamoDB writes per batch | ≈ 12 write units | estimate: `BATCH` put, status update, 3-item transaction (×2 for transactions), 3–4 audit events |
| Time window | **1 hour**: shift end (06:00) to handover (07:00), once per night, 30 nights per month | section 1.2 |
| Worker utilisation target | 70% | leaves headroom for bursts |

The CPU work is less than 1% of the time per batch, so the worker is **I/O-bound**: it spends its time
waiting for AWS API calls, not computing.

Variable cost per batch ≈ DynamoDB 12 × $1.25 per million writes + S3 PUT and GET + 4 SQS requests
≈ **$0.000022**.

## 4.2 Baseline and alternative

| | **Baseline: EKS Deployments + SQS** | **Alternative: API Gateway + Lambda + SQS** |
| --- | --- | --- |
| Runtime | API and worker Pods, always running (2 + 2) | Functions invoked per request and per message |
| Same as local lab | ✅ the same manifests run on k3s and EKS | ❌ needs a different local emulation |
| Fixed monthly cost (dedicated) | ≈ **$235**: EKS control plane ≈ $73, 2 small nodes ≈ $60, ALB ≈ $20, NAT gateway ≈ $35, interface endpoints ≈ $45 | ≈ **$0** |
| Variable cost per batch | ≈ $0.000022 | ≈ $0.000022 + ≈ $0.0000018 (Lambda + API Gateway) |
| Cold start | none | possible delay of a few hundred ms after idle periods |
| Scaling | KEDA on queue depth + node autoscaler, from seconds to minutes | automatic per message, up to the account concurrency limit |
| Single-result guarantee | conditional writes | the same conditional writes (independent of runtime, section 3.4) |

### Justification of the baseline

I choose EKS as the baseline for three reasons:

1. **Parity with the local lab.** The Deployments, probes, Services and rollout behaviour tested on k3s
   are the ones that run on AWS. The acceptance plan therefore tests what will be deployed.
2. **Shared platform assumption.** The platform team already operates an EKS cluster for other
   workloads. Night Shift then adds only its Pods (requests of 100m CPU each) and an ALB rule, so its
   marginal fixed cost is small. The ≈ $235 above is the cost of a cluster dedicated to Night Shift alone.
3. **No cold starts at handover.** Workers are already polling when the last batches arrive.

**Trade-off.** If no shared cluster exists, the serverless alternative is clearly cheaper for 100 batches
per night: about $0 instead of ≈ $235 per month. That is the main condition for changing (section 4.4).

## 4.3 Load table (fixed batch size, 1-hour window)

| Load in the window | Average arrival rate | Likely bottleneck | Resources needed (baseline) | Variable cost per shift | Change needed? |
| --- | --- | --- | --- | --- | --- |
| **1 batch** | — | none; latency is the long-poll wait (≤ 20 s) | 2 API + 2 worker Pods (minimum for availability) | < $0.001 | No |
| **A few (5)** | bursts of 5 at once | none; the queue absorbs the burst, 2 workers drain it in < 1 s | same | < $0.001 | No |
| **Tens (50)** | design peak: 10 at once | none; 10 simultaneous batches are drained by 2 workers in ≈ 0.8 s | same | ≈ $0.001 | No (design workload: 100/shift) |
| **Hundreds (500)** | 0.14 batches/s | none; the 2 workers are ≈ 1–2% busy | same | ≈ $0.01 | No |
| **Thousands (5,000)** | 1.4 batches/s | none on average (≈ 0.3 workers busy); large bursts wait seconds in the queue | 2 workers, scaled to 4 by KEDA during bursts; 2 API Pods | ≈ $0.11 | Enable KEDA autoscaling on queue depth |
| **Millions (1,000,000)** | **278 batches/s**, 12.8 MB/s inbound | **Worker concurrency** (≈ 60 Pods), **API upload bandwidth** (≈ 100 Mbit/s), **evidence storage growth** (46 GB/shift) | ≈ 60 worker Pods on ≈ 8 extra nodes for the window (Karpenter), 4–6 API Pods, DynamoDB on-demand ≈ 3,300 writes/s | ≈ $22 (+ ≈ $0.35 for extra nodes) | Yes: see 4.4 |

How the worker count is estimated: workers = rate × 0.15 s ÷ 0.7. For example, 278/s × 0.15 s ÷ 0.7 ≈ 60.

**Checks of service limits at 1,000,000 batches per hour.**

| Service | Load | Limit | Verdict |
| --- | --- | --- | --- |
| S3 | ≈ 280 PUT/s on the prefix `evidence/` | 3,500 PUT/s per prefix | OK |
| SQS standard queue | ≈ 1,100 requests/s | nearly unlimited | OK |
| DynamoDB, per team partition (`GSI1PK = TEAM#…`) | ≈ 110 audit writes/s per team (10 teams) | 1,000 writes/s per partition | OK, but it would fail with only 1–2 very busy teams |
| Lambda (alternative) | concurrency ≈ 278 × 0.15 ≈ 42 | default 1,000 | OK |

## 4.4 When to change the infrastructure and what it would cost

| Trigger | Change | Cost impact |
| --- | --- | --- |
| No shared EKS cluster, and load stays below thousands of batches per shift | Move to the **serverless alternative** (API Gateway + Lambda + SQS); keep S3, DynamoDB and Cognito | Saves ≈ $235/month; needs a new local emulation and new acceptance runs |
| Queue age > 60 s or report delay approaching the 5-minute objective (thousands) | **KEDA** scales workers on queue length; a node autoscaler (Karpenter) adds nodes | Pays only for extra nodes during the window: cents per night |
| Inbound upload approaching API bandwidth (hundreds of thousands and more) | Clients upload directly to S3 with a **presigned URL** issued by the API; S3 then triggers the job | Removes the API bottleneck; S3 requests cost the same |
| Evidence grows by tens of GB per shift (millions) | **Compress** batches (gzip, about 5–8× for this JSON) and add an S3 lifecycle rule to **Glacier Instant Retrieval** after 30 days | Without it, 1 year of evidence at 1M batches per shift ≈ 16.8 TB ≈ **$390/month** in S3 Standard; with both changes, roughly a tenth of that |
| One team concentrates most of the traffic | Shard the audit GSI key (`TEAM#team-2#<0–9>`) | No extra cost; slightly more complex queries |

At the design workload (100 batches per shift), the variable cost is ≈ **$0.07 per month**. The fixed
infrastructure therefore dominates the cost, and the decision between EKS and serverless matters more
than any per-request optimisation.
