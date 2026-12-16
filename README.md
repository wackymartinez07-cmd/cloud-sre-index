# Cloud SRE labs

[Run your first lab](#run-your-first-lab) · [All 19 projects](#all-19-projects) · [Verification results](verification.json) · [Blockers and fixes](blockers.md)

A worker dies after a write. The next worker gets the same job. **How do you know whether to repeat the write?**

Start with a [Kinesis consumer](https://github.com/wackymartinez07-cmd/aws-sre-labs/tree/main/labs/checkpoint-restart) that has two rows in its database and only one checkpoint. Then try the [Azure repair queue](https://github.com/wackymartinez07-cmd/azure-repair-queue), where the evidence is split across three services. Both exercises force a crash at a specific point and check the stored result after restart.

These are local incident simulations with synthetic data. The 15 short labs run in disposable pods. Four larger projects build a fresh Kubernetes cluster for each run. Nothing deploys to a cloud account.

![Local verification: all 19 projects passed, including four ConfigMap recovery checks. All 19 sandboxes were removed.](architecture/run.png)

## Pick a starting point

| Collection | Five short labs | Cluster exercise |
|---|---|---|
| AWS | [Ingress, secrets, replay, change gates and logs](https://github.com/wackymartinez07-cmd/aws-sre-labs) | [Recover an interrupted blue/green release](https://github.com/wackymartinez07-cmd/aws-release-guard) |
| Google Cloud | [Concurrent writes, paging, key rotation and missing signals](https://github.com/wackymartinez07-cmd/gcp-sre-labs) | [Recover one alert across two worker failures](https://github.com/wackymartinez07-cmd/gcp-burn-rate) |
| Azure | [Leases, receipts, competing claims, DNS and secret recovery](https://github.com/wackymartinez07-cmd/azure-sre-labs) | [Finish a job without repeating the write](https://github.com/wackymartinez07-cmd/azure-repair-queue) |

**Capstone:** [Multicloud continuity](https://github.com/wackymartinez07-cmd/multicloud-continuity). Two readers lose their active S3 copy. They must verify the Azure replica and agree on one promotion through a generation-checked Google Cloud Storage object. Only this index and the capstone checkout are needed.

## Run your first lab

Use an empty parent directory and an account with read access to the two repositories. If you already cloned this index, put the lab repository beside it and start at `cd cloud-sre-index` from their parent directory.

```sh
git clone https://github.com/wackymartinez07-cmd/cloud-sre-index.git
git clone https://github.com/wackymartinez07-cmd/aws-sre-labs.git
cd cloud-sre-index
./lab list
./lab prepare aws-03
./lab demo aws-03
./lab verify aws-03
```

The input is **2, 3, 5**. Watch for a restart after the second write. One record arrives twice, but the sum must be **10**, not 13. The final empty read must leave the third checkpoint intact.

- **Prepare** downloads pinned tools and builds a local runner. Files stay under `.artifacts/` and in rootless container storage. After a code change, prepare again. An unchanged second preparation should report `changed=0`.
- **Demo** shows the fault and recovery. Project screenshots show selected output or event fields from these runs, with identifiers shortened where noted.
- **Verify** starts a fresh sandbox and checks service state, not just printed output. Look for a final no-change plan, deletion of the owned resources, empty state and removal of the sandbox. A failed cleanup fails the run.

To switch projects, clone the repository linked below and replace `aws-03` in all three commands. Exit 2 means invalid arguments or an unknown ID. Exit 1 means a prerequisite, assertion or teardown failed.

## Requirements

- Linux x86-64 as a non-root user, Python 3.11+ for the launcher, rootless Podman with user namespaces and cgroup v2. Setup needs access to public downloads. Do not pass cloud credentials, a host cluster context or a Docker socket.
- For Google Cloud and the capstone, install GNU `patch`. The first preparation builds a [patched Floci GCP image](ops/floci-gcp-kms.patch) from pinned source in a container. It downloads the compiler and Maven dependencies, runs the KMS tests and builds a native executable. No host JDK is needed.
- For cluster projects, run one at a time with cgroup delegation available. Bootstrap may fetch public controller packages. The operator creates a loopback kubeconfig and checks that a control client can reach a peer while the isolated workload can reach only loopback in the connectivity test.

## All 19 projects

Each ID links to the story, fixture and commands. The service links show what the emulators support. OpenTofu creates the resources listed before the arrow; the application performs the action after it.

<details>
<summary>Browse projects by ID and service</summary>

| Project | What to investigate | Emulator API and exercise |
|---|---|---|
| [`aws-01`](https://github.com/wackymartinez07-cmd/aws-sre-labs/tree/main/labs/ingress-drift) | Repair public ingress without losing the private rule | [VPC and security group → compare ingress rules](https://github.com/floci-io/floci/blob/2.6.0/docs/services/ec2.md) |
| [`aws-02`](https://github.com/wackymartinez07-cmd/aws-sre-labs/tree/main/labs/secret-cutover) | Reject a bad secret and roll back a promotion | [Secret metadata → change version labels](https://github.com/floci-io/floci/blob/2.6.0/docs/services/secrets-manager.md) |
| [`aws-03`](https://github.com/wackymartinez07-cmd/aws-sre-labs/tree/main/labs/checkpoint-restart) | Replay a stream after a checkpoint crash | [Kinesis stream → replay a committed write](https://github.com/floci-io/floci/blob/2.6.0/docs/services/kinesis.md) |
| [`aws-04`](https://github.com/wackymartinez07-cmd/aws-sre-labs/tree/main/labs/maintenance-gate) | Fail closed on incomplete change signals | [Role and state machine → inspect a blocked execution](https://github.com/floci-io/floci/blob/2.6.0/docs/services/step-functions.md) |
| [`aws-05`](https://github.com/wackymartinez07-cmd/aws-sre-labs/tree/main/labs/log-forensics) | Find failed requests across paginated log streams | [Log group → page through failed requests](https://github.com/floci-io/floci/blob/2.6.0/docs/services/cloudwatch.md) |
| [`gcp-01`](https://github.com/wackymartinez07-cmd/gcp-sre-labs/tree/main/labs/manifest-race) | Prevent two writers from replacing the same manifest | [Bucket → race conditional uploads](https://github.com/floci-io/floci-gcp/blob/0.14.0/docs/services/gcs.md) |
| [`gcp-02`](https://github.com/wackymartinez07-cmd/gcp-sre-labs/tree/main/labs/page-routing) | Page once despite message redelivery | [Topic and two subscriptions → record and acknowledge messages](https://github.com/floci-io/floci-gcp/blob/0.14.0/docs/services/pubsub.md) |
| [`gcp-03`](https://github.com/wackymartinez07-cmd/gcp-sre-labs/tree/main/labs/key-rotation) | Recover reads after disabling an old key | [Ring and key → disable a version](https://github.com/floci-io/floci-gcp/blob/0.14.0/docs/services/kms.md) |
| [`gcp-04`](https://github.com/wackymartinez07-cmd/gcp-sre-labs/tree/main/labs/missing-signal) | Distinguish a quiet interval from missing telemetry | [Log metric → read Monitoring points](https://github.com/floci-io/floci-gcp/blob/0.14.0/docs/services/logging.md) |
| [`gcp-05`](https://github.com/wackymartinez07-cmd/gcp-sre-labs/tree/main/labs/broken-pager) | Repair an alert policy with no enabled route | [Policy and channel → repair a broken reference path](https://github.com/floci-io/floci-gcp/blob/0.14.0/docs/services/cloud-monitoring.md) |
| [`azure-01`](https://github.com/wackymartinez07-cmd/azure-sre-labs/tree/main/labs/leader-lease) | Reject a stale leader after a lease transfer | [Storage account → fence a blob lease](https://github.com/floci-io/floci-az/blob/0.18.0/docs/services/blob.md) |
| [`azure-02`](https://github.com/wackymartinez07-cmd/azure-sre-labs/tree/main/labs/lost-receipt) | Recover a queue message after a stale delete | [Storage account → rotate a queue receipt](https://github.com/floci-io/floci-az/blob/0.18.0/docs/services/queue.md) |
| [`azure-03`](https://github.com/wackymartinez07-cmd/azure-sre-labs/tree/main/labs/maintenance-budget) | Serialize competing claims for one maintenance slot | [Storage account → claim a row with its ETag](https://github.com/floci-io/floci-az/blob/0.18.0/docs/services/table.md) |
| [`azure-04`](https://github.com/wackymartinez07-cmd/azure-sre-labs/tree/main/labs/private-dns-drift) | Correct an address without overwriting a newer edit | [Private DNS zone → correct a stale record](https://github.com/floci-io/floci-az/blob/0.18.0/docs/services/network.md) |
| [`azure-05`](https://github.com/wackymartinez07-cmd/azure-sre-labs/tree/main/labs/vault-recovery) | Recover both versions of a deleted secret | [Vault → recover two secret versions](https://github.com/floci-io/floci-az/blob/0.18.0/docs/services/key-vault.md) |
| [`aws-release-guard`](https://github.com/wackymartinez07-cmd/aws-release-guard) | Roll back a bad blue/green cutover | [Route 53](https://github.com/floci-io/floci/blob/2.6.0/docs/services/route53.md) and [DynamoDB](https://github.com/floci-io/floci/blob/2.6.0/docs/services/dynamodb.md) → gate a cutover |
| [`gcp-burn-rate`](https://github.com/wackymartinez07-cmd/gcp-burn-rate) | Page on sustained impact, not duplicate telemetry | [Pub/Sub](https://github.com/floci-io/floci-gcp/blob/0.14.0/docs/services/pubsub.md) and [Storage](https://github.com/floci-io/floci-gcp/blob/0.14.0/docs/services/gcs.md) → evaluate two burn windows |
| [`azure-repair-queue`](https://github.com/wackymartinez07-cmd/azure-repair-queue) | Fence and resume competing repair workers | [ARM storage deployment](https://github.com/floci-io/floci-az/blob/0.18.0/docs/services/deployments.md) → resume a fenced repair |
| [`multicloud-continuity`](https://github.com/wackymartinez07-cmd/multicloud-continuity) | Serve verified release bytes through primary failure | [S3](https://github.com/floci-io/floci/blob/2.6.0/docs/services/s3.md), Blob and GCS → promote a verified copy |

</details>

## What the runs established

[The verification record](verification.json) covers **19 passing projects**, 22 healthy tests and 22 incident tests. In all four cluster runs, Crossplane restored a deleted ConfigMap with a new UID and the same scenario data. Each sandbox was removed. These are results from the recorded Linux environment, not uptime or recovery guarantees.

One test exposed a problem in the emulator itself: stock Floci GCP 0.14.0 decrypted old ciphertext after its key version was disabled. The same request returned HTTP 400 `FAILED_PRECONDITION` with the local fix, while the new version kept working. [Blockers and retests](blockers.md) records the original responses, the patch and the other setup failures.

## Where the boundary falls

| Emulator and provider | Local evidence | Outside the test |
|---|---|---|
| [Floci 2.6.0](https://github.com/floci-io/floci/blob/2.6.0/compatibility-tests/compat-opentofu/provider.tf) · AWS 5.100.0 | API reads on port 4566, saved plans and application state | Traffic filtering, IAM enforcement, actual DNS propagation |
| [Floci GCP 0.14.0](https://github.com/floci-io/floci-gcp/blob/0.14.0/compatibility-tests/compat-opentofu/provider.tf) + [local KMS patch](ops/floci-gcp-kms.patch) · Google 7.36.0 | REST on 4588, disabled-version refusal, generation checks and recorded delivery | Managed service timing, hardware key custody, actual paging |
| [Floci AZ 0.18.0](https://github.com/floci-io/floci-az/blob/0.18.0/docs/terraform.md) · AzureRM 3.117.1 | [ARM](https://github.com/floci-io/floci-az/blob/0.18.0/docs/services/arm.md) and local data APIs on 4577, separate child checks | Zone survival, private network routing, production retention |

Ansible runs on localhost. [OpenTofu](https://opentofu.org/docs/cli/commands/init/) loads only the selected provider archives from a local mirror. AzureRM trusts the run’s own certificate inside the runner. Data calls alone cannot prove a storage account exists. The runner checks ARM first. Some histories and KMS identities can outlive resource deletion; the last boundary is removal of the in-memory emulator.

[Crossplane](https://docs.crossplane.io/latest/composition/compositions/) owns the configuration and Deployment, not cloud resources. In a cluster drill, watch the XR switch from healthy to incident. The test deletes the owned ConfigMap and expects a new UID with the same run and scenario before removing the XR. A manifest alone cannot establish reconciliation.

## Diagrams and publication checks

![The operator runs one of 15 pod labs or four cluster projects. Each project has its own local architecture diagram.](architecture/portfolio.svg)

[Map source](architecture/portfolio.architecture.json) · [Interactive map](architecture/portfolio.html) · [Catalog](catalog.json) · [Pinned tools](tools.lock.json)

Open the HTML files locally to explore the diagrams. To rebuild the overview and one project with [Archify](https://github.com/tt-a1i/archify/tree/v3.3.5), run:

```sh
./lab prepare index
./lab diagram index
./lab diagram aws-03
```

For a full publication check, put all eight checkouts in a dedicated directory with no other entries. The render receipts are local, so render the overview and each project before running the audit:

```sh
./lab prepare index
./lab diagram index
./lab list | while read -r id rest; do
  ./lab diagram "$id" || exit 1
done
./lab audit
```

The audit checks the file list, local links, reviewed screenshot hashes, sensitive content patterns and diagram receipts. It does not run the incident tests, create a remote or publish files.
