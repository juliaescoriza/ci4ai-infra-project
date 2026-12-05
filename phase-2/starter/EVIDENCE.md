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
| EKS cluster name and status after creation | `create-cluster` → `CREATING`; after `wait cluster-active`, `describe-cluster` → `ACTIVE` and `list-clusters` → `["museum-lab"]`. Node container was attached to two bridges (`bridge` 172.17.0.2 and `museum-lab-net` 172.19.0.3); disconnected `bridge` and restarted the node. |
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

**Predict.** If the Service selector matched no Pods, what would you expect to find in its list of ready endpoints? If the selector matched no Pods, the Service would still get a ClusterIP, but its EndpointSlice would list
no ready endpoints, so connections to `catalogue:80` would fail (connection refused or timeout).

| Check | What I observed |
| --- | --- |
| Deployment readiness and image tag | `rollout status` → successfully rolled out; 2/2 Pods `Running`, `1/1` ready, image `museum-catalogue:v1`. |
| Catalogue Service type, port and target port | `ClusterIP` 10.100.180.31, port `80/TCP`, targetPort `http/TCP` (named container port, 8080). |
| Pod labels and the Service selector that matched them | Pods labelled `app=catalogue` (plus `pod-template-hash`); Deployment `matchLabels` and Service selector both app=catalogue. |
| Each ready Pod address and its matching Service endpoint address | Pods 10.42.0.6 (`…-2vhq2`) and 10.42.0.5 (`…-k9tp9`); EndpointSlice `catalogue-mf8hw` lists `10.42.0.5,10.42.0.6` on port 8080; `describe svc` → `10.42.0.5:8080,10.42.0.6:8080`. |

## 3. Give the invited researcher access

**Predict.** Who can create an account? Which address should receive the sign-in response, and which path should open next when the researcher starts from the PDF bookmark? …

| Check | What I observed |
| --- | --- |
| Pool invitation policy, guest status and action that made the account ready | … |
| Registered client grant, scopes and callback | … |
| Gate readiness and Service types for the gate and catalogue | … |
| Direct PDF request in an empty profile, including the first response and sign-in path | … |
| Incorrect password, including the outcome and whether the PDF was accessible | … |
| Successful sign-in, including the callback path, final path and document status | … |
| PDF response headers (`Content-Type`, `X-Catalogue-Release`) and one detail read from the field card | … |

Which request did the browser send to Floci? Which request did the gate send from inside Kubernetes? Explain how the token issuer and the token exchange endpoint appear in your configuration. …

## 4. Publish and restore an edition

| Stage | Predicted image and visitor outcomes | Observed Pod image and Deployment revision | Index edition and signed-in PDF status / release header | Fresh visitor status and destination path |
| --- | --- | --- | --- | --- |
| Initial release | Image `museum-catalogue:v1`. Signed-in visitor: index shows the v1 edition and the PDF returns 200 with
`X-Catalogue-Release: v1`. Empty profile: the PDF request is redirected (302) to Floci's sign-in, not served. | … | … | … |
| Update | … | … | … | … |
| Rollback | … | … | … | … |

Which visitor observation establishes that the earlier edition served the PDF again? Which observation establishes that the bookmark still required sign-in? If the first response after a rollout differed from a later one, describe both. …

## 5. Clean up and submit

- **Clean checkout.** Give the working directory, guide sections in execution order, and any commands or changes specific to your run. Explain how to regenerate the local configuration. …
- **Cleanup.** What did the cluster listing and Docker checks show after teardown? …
- **AIAS 3 declaration.** State any tool used, its task, how you checked its output, and what you accepted or changed. If you used no AI, say so. …
