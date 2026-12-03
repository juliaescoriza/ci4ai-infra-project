# The private museum catalogue — individual evidence

Evidence worksheet for *The private museum catalogue* PDF. The section numbers match the handout.

## 1. Start Floci and connect the local clients

**Predict.** How will you check that Floci is healthy? Which client will show that the cluster exists, and which will show that its node is Ready?

…

| Check | What I observed |
| --- | --- |
| Floci service status and published address | … |
| AWS profile, endpoint and initial user pool count | … |
| EKS cluster name and status after creation | … |
| Kubernetes context, API address and node status | … |
| Catalogue image tags available inside the node | … |

Why do AWS CLI and kubectl use different ports on the same laptop? …

## 2. Connect Nginx to an internal Service

**Predict.** If the Service selector matched no Pods, what would you expect to find in its list of ready endpoints? …

| Check | What I observed |
| --- | --- |
| Deployment readiness and image tag | … |
| Catalogue Service type, port and target port | … |
| Pod labels and the Service selector that matched them | … |
| Each ready Pod address and its matching Service endpoint address | … |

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
| Initial release | … | … | … | … |
| Update | … | … | … | … |
| Rollback | … | … | … | … |

Which visitor observation establishes that the earlier edition served the PDF again? Which observation establishes that the bookmark still required sign-in? If the first response after a rollout differed from a later one, describe both. …

## 5. Clean up and submit

- **Clean checkout.** Give the working directory, guide sections in execution order, and any commands or changes specific to your run. Explain how to regenerate the local configuration. …
- **Cleanup.** What did the cluster listing and Docker checks show after teardown? …
- **AIAS 3 declaration.** State any tool used, its task, how you checked its output, and what you accepted or changed. If you used no AI, say so. …
