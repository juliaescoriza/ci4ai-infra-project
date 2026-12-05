# The private museum catalogue — individual evidence

Evidence worksheet for *The private museum catalogue* PDF. The section numbers match the handout.

## 1. Start Floci and connect the local clients

**Predict.** How will you check that Floci is healthy? Which client will show that the cluster exists, and which will show that its node is Ready?

Docker Compose will tell me whether Floci is healthy: `docker compose up --wait` only returns once the
service is running (and healthy, if the image defines a health check), and `docker compose ps floci`
should show the state `running (healthy)` with the port mapping `127.0.0.1:14566->4566/tcp`.
AWS CLI will show that the cluster exists, because it talks to Floci's emulated EKS API:
`aws eks list-clusters` should list `museum-lab` and `describe-cluster` should report `ACTIVE`.
kubectl will show whether the node is Ready, because only the Kubernetes API server inside the k3s node
knows the node's condition: `kubectl get nodes` should show one node with status `Ready`.

| Check | What I observed |
| --- | --- |
| Floci service status and published address | `docker compose ps floci`: `Up (healthy)`, image `floci/floci:2.2.0@sha256:e97cd0c1…`; `docker compose port floci 4566` → `127.0.0.1:14566` (published on loopback only). |
| AWS profile, endpoint and initial user pool count | Profile `museum-local` (from `AWS_PROFILE`), region `us-east-1`, endpoint `http://127.0.0.1:14566`; `list-clusters` → `[]`; `list-user-pools` → `[]` (0 pools). Config files in `.lab/` have mode 600. |
| EKS cluster name and status after creation | `create-cluster` → `CREATING`; after `wait cluster-active`, `describe-cluster` → `ACTIVE` and `list-clusters` → `["museum-lab"]`. Node container was attached to two bridges (`bridge` 172.17.0.2 and `museum-lab-net` 172.19.0.3); in the first attempt `bridge` was disconnected and the node restarted; the recreated cluster kept both networks (see the run-specific issue below). Final status `ACTIVE`. |
| Kubernetes context, API address and node status | Context `museum-local`; server `https://127.0.0.1:16550`; `/readyz` → `ok`; node `i-392115a193743ca38.ec2.internal` `Ready` (v1.32.12+k3s1, INTERNAL-IP 172.17.0.2); CoreDNS rolled out. |
| Catalogue image tags available inside the node | `crictl images` in the node: `museum-catalogue:v1` (d46d9e6fff636), `museum-catalogue:v2` (6d584c4ac11c6), `museum-gate:v7.9.0` (ef3e60b0a7db2). |

**Run-specific issue (step 1.4).**
- First attempt: the node was attached to `bridge` (172.17.0.2) and `museum-lab-net` (172.19.0.3). After
  `docker network disconnect bridge` + `docker restart`, `docker port` showed `0.0.0.0:16550` and
  `[::]:16550`; a second restart gave the same. The node was `exited` (code 0): k3s had registered with its
  bridge address on first start (`Successfully retrieved node IP(s) ["172.17.0.2"]`, flannel on `eth0`) and
  shut down with `failed to find interface with specified node ip` once that interface was removed.
- Retry: deleted the cluster, set the Docker Engine option `"ip": "127.0.0.1"`, recreated the cluster and
  kept both networks. The node stayed `running`, but `docker port` still showed `0.0.0.0:16550`.
- Diagnosis: two throwaway `busybox` containers publishing a port without a host IP, one on the default
  `bridge` and one on `museum-lab-net` (which has `host_binding_ipv4=127.0.0.1`), were both published on
  `0.0.0.0` and `[::]`. Docker Desktop 4.95 (Engine 29.8.2, WSL2) ignores both the daemon default and the
  network option, so the node's API port (requested by Floci with `HostIp: ""`) cannot be bound to loopback
  on this host.
- Decision: continue with the node on both networks; kubectl uses `https://127.0.0.1:16550` and needs the
  client certificate in `.lab/kubeconfig`. Mitigation: a Windows Firewall rule blocks inbound TCP 16550 from
  other hosts (loopback is not filtered). The final mapping is therefore **not** the required
  `127.0.0.1:16550`.
- On the Windows host, `Get-NetTCPConnection -LocalPort 16550` shows listeners on `127.0.0.1` and `::1` (PID 21196) and on `::` (PID 5268): IPv4 is loopback-only, but IPv6 listens on all interfaces.

**Why do AWS CLI and kubectl use different ports on the same laptop?**
They talk to two different servers in two different containers. AWS CLI calls Floci's emulated AWS APIs (EKS, Cognito), which listen on port 4566 in the Floci container and are published on 127.0.0.1:14566.
kubectl calls the Kubernetes API server that runs inside the k3s node container on port 6443, published on port 16550. A host port can only be bound by one listener, so each server needs its own host port.
Floci knows that the cluster exists; only the Kubernetes API knows whether its node is Ready.

## 2. Connect Nginx to an internal Service

**Predict.** If the Service selector matched no Pods, what would you expect to find in its list of ready endpoints?

The Service would still get a ClusterIP, but its EndpointSlice would list no ready endpoints, so connections to `catalogue:80` would fail (connection refused or timeout).

| Check | What I observed |
| --- | --- |
| Deployment readiness and image tag | `rollout status` → successfully rolled out; 2/2 Pods `Running`, `1/1` ready, image `museum-catalogue:v1`. |
| Catalogue Service type, port and target port | `ClusterIP` 10.100.180.31, port `80/TCP`, targetPort `http/TCP` (named container port, 8080). |
| Pod labels and the Service selector that matched them | Pods labelled `app=catalogue` (plus `pod-template-hash`); Deployment `matchLabels` and Service selector both app=catalogue. |
| Each ready Pod address and its matching Service endpoint address | Pods 10.42.0.6 (`…-2vhq2`) and 10.42.0.5 (`…-k9tp9`); EndpointSlice `catalogue-mf8hw` lists `10.42.0.5,10.42.0.6` on port 8080; `describe svc` → `10.42.0.5:8080,10.42.0.6:8080`. |

## 3. Give the invited researcher access

**Predict.** Who can create an account? Which address should receive the sign-in response, and which path should open next when the researcher starts from the PDF bookmark? 

Only an administrator should be able to create accounts: the catalogue is private and researchers are
invited, so self-registration must be disabled (`AllowAdminCreateUserOnly: true`).

The guest signs in on Floci's hosted sign-in page, opened by the browser at
`http://127.0.0.1:14566/cognito-idp/oauth2/authorize`. The authorization code must be sent to the gate's
registered callback `http://127.0.0.1:18080/oauth2/callback`. After the callback, the browser should open
the original path `/objects/field-card.pdf`, because the gate keeps the requested URL in the OAuth `state`.

Browser requests: the visitor's requests to the gate (127.0.0.1:18080), the redirect to Floci's
authorize/sign-in page (127.0.0.1:14566) and the redirect back to the gate's callback. Gate (Pod) requests:
the code-for-token exchange and the JWKS download, both to `floci:4566`, and the proxied requests to
`catalogue:80`. A token request to 127.0.0.1 inside the Pod would go to the Pod's own loopback, where
nothing listens on 14566, so it would be refused.

| Check | What I observed |
| --- | --- |
| Pool invitation policy, guest status and action that made the account ready | Pool `museum` (`us-east-1_b3bdae4c4`) with `AllowAdminCreateUserOnly: true` (invite-only). `museum-guest` created with a verified email and `SUPPRESS`; Floci already reported `CONFIRMED`/enabled before the password was set (real Cognito would show `FORCE_CHANGE_PASSWORD`). The call that made the guest ready to sign in was `admin-set-user-password --permanent`: until then no usable password existed. Status after: `CONFIRMED`, `Enabled: true`. |
| Registered client grant, scopes and callback | Client `catalogue-gate` (confidential, `--generate-secret`): grant `["code"]`, scopes `["openid","email"]`, callback `["http://127.0.0.1:18080/oauth2/callback"]`, provider `COGNITO`, as predicted. |
| Gate readiness and Service types for the gate and catalogue | `museum-gate` rolled out (1/1 ready, readiness probe `/ping`); Services `catalogue` ClusterIP 10.100.180.31:80 and `museum-gate` ClusterIP 10.100.76.175:8080 — both internal. Floci's discovery document reports issuer `http://127.0.0.1:14566/us-east-1_b3bdae4c4`, identical to `OIDC_ISSUER_URL`. |
| Direct PDF request in an empty profile, including the first response and sign-in path | Fresh guest profile, `GET 127.0.0.1:18080/objects/field-card.pdf` → 302 from the gate (no session cookie) → `GET 127.0.0.1:14566/cognito-idp/oauth2/authorize` → 302 → `GET 127.0.0.1:14566/cognito-idp/login` → 200 (Floci "Sign in" form). The PDF was not served. |
| Incorrect password, including the outcome and whether the PDF was accessible | `museum-guest` + wrong password → `POST 127.0.0.1:14566/cognito-idp/login` → 400; the form is shown again with "Incorrect username or password". No redirect to the gate's callback, no authorization code issued, and the PDF was not accessible. |
| Successful sign-in, including the callback path, final path and document status | Correct password → `POST /cognito-idp/login` (14566) → 302 → `GET /oauth2/callback` (18080) → 302 → `GET /objects/field-card.pdf` (18080) → 200. The browser returned to the original bookmark path. |
| PDF response headers (`Content-Type`, `X-Catalogue-Release`) and one detail read from the field card | `Content-Type: application/pdf`, `X-Catalogue-Release: v1` (also `Cache-Control: private, no-store`, `Gap-Auth: guest@museum.example` added by the gate). Field card: catalogue number Q.17.04, "Needle Inlet — A folded sounding chart"; medium "Ink and coloured pencil on paper", 210 × 148 mm, folded. |

Which request did the browser send to Floci? Which request did the gate send from inside Kubernetes? Explain how the token issuer and the token exchange endpoint appear in your configuration. 
The browser sent the authorization request (`GET /cognito-idp/oauth2/authorize`) and the credentials (`GET`/`POST /cognito-idp/login`) to Floci at the browser-visible address 127.0.0.1:14566, and then carried the authorization code back to the gate's callback. The gate, from inside Kubernetes, sent the code-for-token exchange (`POST http://floci:4566/cognito-idp/oauth2/token`) and fetched the signing keys
(`http://floci:4566/<pool>/.well-known/jwks.json`); those requests never appeared in the browser's Network panel. The token issuer (`OIDC_ISSUER_URL = http://127.0.0.1:14566/<pool>`) is not called by the gate: it is the exact string the gate compares with the `iss` claim in the ID token, and Floci builds it from its browser-visible base URL. The token exchange endpoint (`REDEEM_URL`) is a real network address that the Pod must reach, so it uses the cluster-local Service name `floci:4566`; `127.0.0.1` inside the Pod would be the Pod itself.

## 4. Publish and restore an edition

| Stage | Predicted image and visitor outcomes | Observed Pod image and Deployment revision | Index edition and signed-in PDF status / release header | Fresh visitor status and destination path |
| --- | --- | --- | --- | --- |
| Initial release | Image `museum-catalogue:v1`. Signed-in visitor: index shows the v1 edition and the PDF returns 200 with `X-Catalogue-Release: v1`. Empty profile: the PDF request is redirected (302) to Floci's sign-in, not served. | `museum-catalogue:v1` (Pods `catalogue-65859566bb-2vhq2`, `-k9tp9`), revision 1. | `Index "Private collections catalogue · v1"; PDF 200, application/pdf, X-Catalogue-Release: v1`. | `302 → 127.0.0.1:14566/cognito-idp/oauth2/authorize → /cognito-idp/login (200)`. |
| Update | Image `museum-catalogue:v2`, revision 2. Signed-in visitor: index shows the v2 edition (new claim about the sheltered landing) and the PDF returns 200 `application/pdf` with `X-Catalogue-Release: v2`, without signing in again (the gate cookie is unchanged). Empty profile: 302 to Floci's authorize/sign-in, PDF not served. | `museum-catalogue:v2` (Pods `catalogue-6b4454f6c5-94cft`, `-zrzsh`), revision 2; EndpointSlice endpoints changed from 10.42.0.5/.6 to 10.42.0.8/.9. | Index "Private collections catalogue · v2" with the sheltered-landing claim; PDF 200 `application/pdf`, `X-Catalogue-Release: v2`, no redirect to sign-in (same ETag/Content-Length as v1: the PDF file is identical, only the release header identifies the edition). | `Incognito: 302 → /cognito-idp/oauth2/authorize (302) → /cognito-idp/login (200); PDF not served.` |
| Rollback | `kubectl rollout undo` restores the previous Pod template: image `museum-catalogue:v1`, recorded as a new revision 3 (revision 1 disappears from the history because it is reused). Signed-in visitor: index back to v1, PDF 200 with `X-Catalogue-Release: v1` once the rollout settles (a terminating v2 Pod might answer briefly). Empty profile: still 302 to Floci's sign-in. | `museum-catalogue:v1` (Pods `catalogue-65859566bb-6xkx2`, `-ckc6l`, same ReplicaSet hash as the initial release), revision 3 (history now 2, 3); endpoints 10.42.0.10/.11. | `Index back to "· v1" on the first load after the rollout; PDF 200 application/pdf, X-Catalogue-Release: v1. The gate cookie had expired (30 min): the index request was redirected 302 → authorize → callback without a password prompt, because Floci's own session was still valid.` | `Incognito: 302 → /cognito-idp/oauth2/authorize (302) → /cognito-idp/login (200); PDF not served. (An extra attempt with a non-existent user returned 400 "Incorrect username or password".)` |

Which visitor observation establishes that the earlier edition served the PDF again? Which observation establishes that the bookmark still required sign-in? If the first response after a rollout differed from a later one, describe both. 

The release header establishes the serving edition: the PDF bytes are identical in v1 and v2 (same ETag "6b084f1d-2b5e5" and Content-Length 177637), so only `X-Catalogue-Release` — set by each image's Nginx —
changed from v1 to v2 and back to v1, consistent with the Pod image, the Deployment revision (1 → 2 → 3) and the index edition. The bookmark still required sign-in because, at every stage, a request from an empty profile was answered by the gate with 302 to Floci's authorize endpoint and ended on the sign-in form (200), never on the PDF. In this run the first response after each rollout already showed the new edition; no terminating Pod answered. During the rollback the gate cookie expired, and re-authentication
happened silently through Floci's session.

## 5. Clean up and submit

- **Clean checkout.** Give the working directory, guide sections in execution order, and any commands or changes specific to your run. Explain how to regenerate the local configuration. 

Working directory: `phase-2/starter/` (WSL2 Ubuntu, Bash). Sections executed in the handout order 1.1 →
1.7, 2, 3.1 → 3.4, 4.1, 4.2, 5. Run-specific changes: kubectl v1.32.12 installed in `~/.local/bin`
(Docker Desktop's v1.37 is outside the version skew); in step 1.4 the cluster was recreated and the node
kept on both Docker networks (see section 1); a temporary Windows Firewall rule blocked inbound TCP 16550.
To regenerate: from a clean checkout, run the handout commands in order; every generated file (AWS config,
kubeconfig, pool/client IDs, rendered gate.env, cookie key) is recreated under the ignored `.lab/`, and
`tasks/gate.env` keeps `@POOL_ID@` so it works with any new pool. Details in the repository README.


- **Cleanup.** What did the cluster listing and Docker checks show after teardown? 

`aws eks delete-cluster` → DELETING; after `wait cluster-deleted`, `list-clusters` → `[]`.
`docker compose down --volumes` removed the Floci container, the `museum-lab_floci-data` volume and the
`museum-lab-net` network; `docker ps -a` and `docker volume ls` filtered by `museum-lab` were empty.
`.lab/` removed; `git status` clean. The firewall rule and the Docker Engine `"ip"` setting were reverted.


- **AIAS 3 declaration.** State any tool used, its task, how you checked its output, and what you accepted or changed. If you used no AI, say so. 

**Both phases.** Tool: Claude (Anthropic), used through the claude.ai chat interface in a project that contained the course slides. Every final decision was mine: the AI proposed options and recommendations, and I chose, reviewed and verified what was kept. I used it mainly to explain and guide the commands step by step, to give design recommendations with their justification, and to organise the work into phases and commits.

  - *Phase 1 (design).* The AI recommended design options. I chose among them (deadline, resubmission policy, retention, reviewer scope, baseline vs. serverless alternative). It also drafted the English text of the five sections, the Mermaid diagrams and the acceptance oracle `expected_reports.py`. I checked each section against the handout and the course slides before committing, viewed the diagrams rendered on GitHub, and ran the oracle myself to confirm the handout expectations and the `sha256sum` of the request bodies.
  - *Phase 2 (lab).* The AI explained each handout command before I ran it, proposed the template values with their justification, and helped diagnose the step 1.4 issue from the logs and with controlled tests. It also suggested English wording for predictions and observations. I ran every command on my own laptop, wrote each prediction before the corresponding action, reviewed every template change with `git diff`, and all observations in this file come from my own run.
