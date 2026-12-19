# More read-only tools for k3s-mcp: design

**Status:** design approved 2026-12-19. Claude builds it, with a walkthrough at the end.

## Why

On 2026-12-19 a worker node's disk filled up. The MCP showed that node as `Ready` the whole time, and couldn't say which apps were down, which data lived on the node, or that Argo CD had never been given the app being deployed. Finding that out took `kubectl`. The goal is for Claude to find a problem like that through the MCP alone.

## Goals

- One improved tool and four new ones, all read-only.
- Each tool answers one troubleshooting question in a short result.
- The ServiceAccount gains `list` on only the resources these tools call.

## Non-goals

- Anything that changes the cluster.
- Prometheus queries, such as disk usage over time. That is the next round.
- Live disk usage per node. It needs `nodes/proxy`, which also allows running commands in pods.
- Restructuring `app/main.py`. The new tools follow the pattern already there.

## Must never happen

- Access to `secrets`, a `*` in the ClusterRole, or any verb other than `list` and the existing `get` on `pods/log`.
- A result containing environment variable values, container arguments, annotations, or a login embedded in a repository URL.

## The tools

### `list_nodes` (improved)

Two new fields. Existing fields keep their names and meaning. No new permissions.

| Field | Value |
|---|---|
| `pressure` | Which of `DiskPressure`, `MemoryPressure`, `PIDPressure` are true, e.g. `["DiskPressure"]`. Empty list when healthy |
| `taints` | Reasons the node refuses pods, as `key:Effect` or `key=value:Effect` |

`schedulable` still means "not cordoned", so the description tells the model to check `taints` too.

### `list_workloads(namespace="", only_problems=False)`

Every Deployment, StatefulSet and DaemonSet: `namespace`, `kind`, `name`, `ready` (`"1/2"`), `updated` (`"1/2"`, pods on the newest version), `old_pods` (how many pods still run the previous version), `images`.

A workload is a problem when `ready` or `updated` is below the wanted number, or when `old_pods` isn't 0. The last rule matters for apps with one copy: Kubernetes keeps the old pod until the new one works, so a broken new version still shows `1/1` ready and `1/1` updated. Scaled to zero is `"0/0"` and healthy. Problems are listed first, so the 200-item cap can't hide one.

### `list_volumes(namespace="")`

`claim` (`"namespace/name"`), `status`, `size`, `node`, `reclaim_policy`, `storage_class`, `volume`.

- `node` is the node the data is tied to, or `null` when the volume doesn't name one (some volume types work from any node).
- Claims still waiting for a volume are included with `volume: null`. Volumes without a claim have `claim: null`.
- The description says that `Delete` erases the data when the claim is deleted, and that `size` is what was requested, not a limit or the space in use.

### `list_exposed(namespace="")`

How each app is reached from outside the cluster: `namespace`, `via` (`Ingress`, `LoadBalancer` or `NodePort`), `addresses`, `service`, `port`.

- One entry per Ingress path and per Service port.
- Ingress addresses are URLs, `https://` only when that host has TLS. No host is shown as `*`.
- NodePort addresses are `any-node:<port>`. A LoadBalancer without an address yet has an empty list.

### `argocd_apps(only_problems=False)`

`name`, `namespace`, `sync`, `health`, `revision` (7 characters), `sources`, `last_sync`, `message`.

- A problem is anything not `Synced` and `Healthy`. Problems are listed first.
- `message` is Argo CD's error, or the last sync's message if it didn't succeed. Otherwise `null`. At most 300 characters.
- Logins inside URLs are removed from `sources` and `message`.

## Approaches considered

| Approach | Trade-off |
|---|---|
| **A few specific tools (chosen)** | Narrow permissions and short results. Each new question needs a new tool |
| One "read anything" tool | Covers everything at once, but needs broad permissions, returns very large results, and could expose configuration values |
| One "cluster health" summary | Fewest calls, but hides the details needed to explain a problem |

## Permissions added

| API group | Resources | Verb |
|---|---|---|
| core | `services`, `persistentvolumes`, `persistentvolumeclaims` | `list` |
| `apps` | `deployments`, `statefulsets`, `daemonsets` | `list` |
| `networking.k8s.io` | `ingresses` | `list` |
| `argoproj.io` | `applications` | `list` |

## Release

- Image `ghcr.io/jaydendh/k3s-mcp:0.2.0`. Tags are never reused.
- The permissions and the new image tag ship in the same commit, so the new tools never run without their access.
- Argo CD deploys it once the commit ID in the Homelab repo's `kubernetes/apps/k3s-mcp/kustomization.yaml` is updated.

## Calls made while writing this

- **Tests are new here.** The repo has none, so this adds `pytest` with fake cluster data. Tests need no cluster and no token.
- **Library versions get pinned** to the ones in the running image (`mcp` 2.3.0, `kubernetes` 37.0.3, `fastapi` 0.167.0, `uvicorn` 0.56.0). Without that, rebuilding the image could silently change them.
