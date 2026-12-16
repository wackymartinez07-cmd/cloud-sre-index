# Blockers and retests

The key-rotation drill caught a failure that a successful setup would have missed: a disabled key could still decrypt data. The other incidents below stopped a runner, a cluster or a publication check. Each entry records what failed, what changed and which check passed afterward.

Run the commands from `cloud-sre-index`. For example, run `./lab prepare gcp-03` before `./lab verify gcp-03`. See [pinned versions](tools.lock.json) and [recorded results](verification.json). The research gateway was unavailable and search quota ran out, so the findings rely on the linked documentation, tagged source and local retests. They describe this environment, not a managed deployment.

## Resolved locally: a disabled key version still decrypted old ciphertext (`gcp-03`)

On stock Floci GCP 0.14.0, `./lab verify gcp-03` read back `DISABLED` for version 1, but the service still returned HTTP 200 for its ciphertext. Changing the primary to version 2 should leave version 1 usable. Disabling version 1 should not. Google documents both the [key-state rule](https://cloud.google.com/kms/docs/key-states) and the [propagation delay](https://cloud.google.com/kms/docs/consistency) in managed KMS.

Waiting wouldn’t fix the emulator. Its [symmetric decrypt method](https://github.com/floci-io/floci-gcp/blob/0.14.0/src/main/java/io/floci/gcp/services/cloudkms/CloudKmsService.java#L515-L525) looked up the version in the ciphertext but never checked its state. The [local patch](ops/floci-gcp-kms.patch) calls the service’s existing `requireEnabled` check on that version, not on the current primary. The [REST handler](https://github.com/floci-io/floci-gcp/blob/0.14.0/src/main/java/io/floci/gcp/services/cloudkms/CloudKmsHttpController.java#L398-L420) returns the [existing error](https://github.com/floci-io/floci-gcp/blob/0.14.0/src/main/java/io/floci/gcp/core/common/GcpException.java#L123-L125). The client and its assertions didn’t change.

`./lab prepare gcp-03` built `0.14.0+kms.1` locally from [the 0.14.0 source](https://github.com/floci-io/floci-gcp/tree/8c909f5fa74e81489b4e7d93f9144bfc75582337). All 49 selected service, REST and gRPC tests passed, including the new rotation regression. `./lab verify gcp-03` and `./lab demo gcp-03` both passed: disabled v1 returned HTTP 400 `FAILED_PRECONDITION`, v2 still decrypted, and re-enabling v1 restored both reads. Teardown removed the pod and its non-deletable in-memory KMS identities. The other six projects that use this image also passed. This is a local build, not an upstream release.

### Resolved: the native executable needed zlib

The first build passed the Java tests, but `gcp-03` and `gcp-01` timed out at the service probe. Both stopped before provisioning and removed their pods. Running the executable in isolation exposed the loader error: `libz.so.1` was missing. The [tagged native build recipe](https://github.com/floci-io/floci-gcp/blob/0.14.0/docker/Dockerfile.native#L34-L36) explains that Mandrel links zlib dynamically and the minimal runtime doesn’t ship it. The [local package](ops/floci-gcp.Containerfile) copies that library from the pinned builder and checks for unresolved libraries during the build. Both probes passed on the rebuilt image. No host library or timeout changed.

## Resolved during setup

### The first emulator processes did not become ready

The AWS readiness check timed out. The startup log showed a write probe failing under `/app/data`: [Resource Explorer 2 defaults to hybrid storage](https://github.com/floci-io/floci/blob/2.6.0/src/main/resources/application.yml#L302-L303) even with the global memory setting. Azure separately failed to write its local certificate. Both upstream entrypoints normally [switch the AWS process to the image user](https://github.com/floci-io/floci/blob/2.6.0/docker/entrypoint.sh) or [prepare Azure’s data directory](https://github.com/floci-io/floci-az/blob/0.18.0/docker/entrypoint.sh). The runner now starts the application directly as UID 1001, sets the AWS service override to memory and leaves [Azure’s extra 443 listener](https://github.com/floci-io/floci-az/blob/0.18.0/src/main/resources/application.yml#L45-L52) off. The API probes, `./lab verify aws-03` and the Azure storage drills passed without host mounts or added workload privileges.

### The Google provider tried to discover a public identity

Google’s provider tried to reach a public OpenID user-info URL during local planning. The isolated network blocked it. [Provider 7.36.0](https://github.com/hashicorp/terraform-provider-google/blob/v7.36.0/google/transport/config.go#L767-L789) skips that lookup outside the default universe. The local provider uses `universe_domain = "localhost"`, explicit service URLs and a synthetic token. All five Google labs reached their service assertions. The KMS failure appeared after provisioning and required a separate fix.

### The publication audit flagged five candidates

The first scan flagged a machine-path expression in the scanner itself, a certificate-header comparison in the Azure readiness check, a synthetic `credentials.json` fixture and two empty Python package markers. The scanner now distinguishes a literal prefix from PEM data, and accepts [empty `__init__.py` files](https://docs.python.org/3.13/tutorial/modules.html#packages). The synthetic file is now `cutover.json`; the rule against credentials files remains. `./lab verify aws-02` passed after the rename. The [audit](ops/audit.py) passed across all eight checkouts and rejected separate fixtures for leaked material, unsafe paths, stale maps and a missing browser check. A clean file scan does not certify cloud behavior.

### The browser gate failed on the first portfolio render

Archify’s browser check failed in the original container. The same renderer passed with a private, writable tmpfs for Chromium’s temporary files. That change establishes a working configuration, not a confirmed Chromium root cause. The [renderer](ops/diagrams.py) runs without external networking, as an unprivileged user, with the browser sandbox enabled. `./lab diagram index` passed the [Archify 3.3.5](https://github.com/tt-a1i/archify/tree/v3.3.5/archify) validation, delivery, strict and browser gates and exported the SVG. See [Podman’s tmpfs options](https://docs.podman.io/en/latest/markdown/podman-run.1.html#tmpfs-fs).

### kind could not create a rootless cluster

kind reported that the process needed `Delegate=yes`. The existing cgroup did not delegate all required controllers. The [documented rootless user scope](https://kind.sigs.k8s.io/docs/user/rootless/) provided CPU, memory and PID delegation for the command only. A new single-node cluster came up on a loopback API address. No system service settings changed.

### kube-proxy crashed and cluster DNS never became ready

The first Helm wait timed out. The kube-proxy log said `fsnotify watcher init: too many open files`. [kind’s troubleshooting guide](https://kind.sigs.k8s.io/docs/user/known-issues/) identifies inotify limits as a possible cause. [Kubernetes 1.37.0](https://github.com/kubernetes/kubernetes/blob/v1.37.0/cmd/kube-proxy/app/options.go#L207-L233) starts a watcher when loading a config file. Only on that specific error, [the bootstrap](ops/cluster.py) passes the private cluster’s settings as supported flags instead. It preserves [kind’s rootless conntrack settings](https://github.com/kubernetes-sigs/kind/blob/v0.33.0/pkg/cluster/internal/kubeadm/config.go#L299-L328).

A replacement proxy also hit an OCI device-mount error during container creation. [Kubernetes distinguishes privileged containers from individual capabilities](https://kubernetes.io/docs/concepts/security/linux-kernel-security-constraints/). The replacement now uses network capabilities for routing in the disposable node instead of privileged device access. Both kube-proxy and CoreDNS became ready. The control client reached the peer before and after the isolated client’s failed attempt. The isolated client reached its own loopback listener. No host limits or device permissions changed.

### Crossplane restarted before its function became healthy

The controller log said `couldn't initialize inotify: too many open files`. The [2.5.0 controller](https://github.com/crossplane/crossplane/blob/v2.5.0/cmd/crossplane/core/core.go#L678-L721) starts a webhook server for Usage protection. Its [TLS certificate watcher](https://github.com/kubernetes-sigs/controller-runtime/blob/v0.25.2/pkg/certwatcher/certwatcher.go#L69-L84) opens another inotify instance. These disposable clusters use neither Usages nor Crossplane Providers. The [chart](https://github.com/crossplane/crossplane/blob/v2.5.0/cluster/charts/crossplane/values.yaml#L88-L100) now omits those optional webhooks and Usage support. Don’t copy that choice into a cluster that needs deletion protection. The function reached `Installed=True` and `Healthy=True`, the namespaced XRD became established, and the owned node was removed.
