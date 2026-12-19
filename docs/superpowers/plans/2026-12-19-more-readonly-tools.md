# More Read-Only Tools Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Claude find node, app, storage, address and Argo CD problems through the MCP, without `kubectl`.

**Architecture:** Each tool is a function in `app/main.py` that makes one or more `list` calls and returns short dicts, like the existing four. Tests replace the Kubernetes API objects in `app.main` with fakes. Each task adds the tool's permission next to the tool.

**Tech Stack:** Python 3.12, `mcp` 2.3.0, `kubernetes` 37.0.3, FastAPI, pytest, Kustomize, Argo CD.

**Spec:** `docs/superpowers/specs/2026-12-19-more-readonly-tools-design.md`

## Global Constraints

- Every tool uses `@mcp.tool(annotations=READ_ONLY)`, passes `_request_timeout=API_TIMEOUT`, turns `ApiException` into `_api_error(...)`, and returns at most `MAX_ITEMS` (200) entries.
- Only `list`, plus the existing `get` on `pods/log`. Never `secrets`, never `*`.
- Never return environment variable values, container arguments, annotations, or a login inside a URL.
- Public repo: no tokens, kubeconfig or `.env` contents in code, tests or docs.
- Filter by namespace with `field_selector="metadata.namespace=<ns>"` on the all-namespaces call, or `None` when no namespace is given.
- Keep the file's style: plain comments that explain why, since the owner is learning from this code.
- Builders don't commit. The router commits after review, using the message in each task.
- Run Python as `.venv\Scripts\python.exe` from the repo root.

## Review Focus

- A node that stopped reporting has every condition set to `Unknown`: show `NotReady` and an empty `pressure`, don't crash. (Task 1)
- The image runs before its permissions are applied: each tool says which permission is missing. (Task 2)
- An Ingress path that points at something other than a Service: list it with `service: null`. (Task 4)
- An Argo CD app created seconds ago has no status yet: show `Unknown` for sync and health. (Task 5)
- A repository URL or error message containing `user:token@`: the login never appears in the result. (Task 5)

---

### Task 1: Test setup and node pressure

**Files:**
- Create: `tests/conftest.py`, `tests/test_tools.py`, `tests/test_manifests.py`, `requirements-dev.txt`
- Modify: `requirements.txt`, `app/main.py` (`list_nodes`)

**Interfaces:**
- Produces: the `fake` fixture below, and `rbac()` in `tests/test_manifests.py`, which returns the ClusterRole as a set of `(api_group, resource, verb)`.

- [ ] **Step 1: Pin versions.** `requirements.txt`: `fastapi==0.167.0`, `uvicorn[standard]==0.56.0`, `mcp==2.3.0`, `kubernetes==37.0.3`. `requirements-dev.txt`: `-r requirements.txt` and `pytest`. Install with `.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`.

- [ ] **Step 2: Create `tests/conftest.py`**

```python
import os
from types import SimpleNamespace

import pytest
from kubernetes import config

# app.main reads these when it is imported. Tests must never use the real ones.
os.environ["MCP_TOKEN"] = "test-token"
config.load_incluster_config = lambda *args, **kwargs: None

from app import main  # noqa: E402


@pytest.fixture
def fake(monkeypatch):
    """fake("v1", list_node=[...]) makes main.v1.list_node() return those items.

    Pass an exception instead of a list to make the call fail.
    Returns the list of keyword arguments each call received.
    """

    def install(api_name, **responses):
        calls = []

        def respond_with(response):
            def call(*args, **kwargs):
                calls.append(kwargs)
                if isinstance(response, Exception):
                    raise response
                return SimpleNamespace(items=response)

            return call

        api = SimpleNamespace(**{name: respond_with(r) for name, r in responses.items()})
        monkeypatch.setattr(main, api_name, api, raising=False)
        return calls

    return install
```

- [ ] **Step 3: Write the tests.** In `tests/test_tools.py`, add a `make_node(conditions: dict[str, str], taints=None)` helper built from the `kubernetes.client` models.

```python
def test_list_nodes_shows_disk_pressure_and_taints(fake):
    taint = client.V1Taint(key="node.kubernetes.io/disk-pressure", effect="NoSchedule")
    fake("v1", list_node=[make_node({"Ready": "True", "DiskPressure": "True", "MemoryPressure": "False"}, [taint])])
    node = main.list_nodes()[0]
    assert node["status"] == "Ready"
    assert node["pressure"] == ["DiskPressure"]
    assert node["taints"] == ["node.kubernetes.io/disk-pressure:NoSchedule"]


def test_list_nodes_formats_a_taint_with_a_value(fake):
    taint = client.V1Taint(key="gpu", value="yes", effect="NoExecute")
    fake("v1", list_node=[make_node({"Ready": "True"}, [taint])])
    assert main.list_nodes()[0]["taints"] == ["gpu=yes:NoExecute"]


def test_list_nodes_handles_a_node_that_stopped_reporting(fake):
    fake("v1", list_node=[make_node({"Ready": "Unknown", "DiskPressure": "Unknown"})])
    node = main.list_nodes()[0]
    assert (node["status"], node["pressure"], node["taints"]) == ("NotReady", [], [])
```

In `tests/test_manifests.py`, `test_clusterrole_grants_exactly_what_the_tools_use` asserts that `rbac()` equals `{("", "nodes", "list"), ("", "pods", "list"), ("", "events", "list"), ("", "pods/log", "get")}`.

- [ ] **Step 4: Run** `.venv\Scripts\python.exe -m pytest -q`. Expected: the 3 node tests fail with `KeyError`, and the permissions test passes.

- [ ] **Step 5: Add `pressure: list[str]` and `taints: list[str]` to `list_nodes()`.** Describe both in the docstring, and say that `schedulable` only means "not cordoned".

- [ ] **Step 6: Run** the same command. Expected: 4 passed.

- [ ] **Step 7: Commit** `Show disk and memory pressure and taints in list_nodes`

---

### Task 2: `list_workloads`

**Files:** Modify `app/main.py`, `k8s/clusterrole.yaml`, `tests/test_tools.py`, `tests/test_manifests.py`

**Interfaces:**
- Consumes: `fake`, `rbac()`
- Produces: `apps = client.AppsV1Api()`, and `list_workloads(namespace: str = "", only_problems: bool = False) -> list[dict]`

| Kind | Wanted | Ready | Updated |
|---|---|---|---|
| Deployment, StatefulSet | `spec.replicas`, 1 if unset | `status.ready_replicas` | `status.updated_replicas` |
| DaemonSet | `status.desired_number_scheduled` | `status.number_ready` | `status.updated_number_scheduled` |

- [ ] **Step 1: Write the tests** with a `make_deployment(name, wanted, ready, updated, env=None)` helper, and a `fake_apps(...)` helper that fakes all three list calls and defaults each to empty:
  - `test_list_workloads_reports_each_kind`: one of each kind gives `kind` values `{"Deployment", "StatefulSet", "DaemonSet"}`. The 1-of-2 Deployment has `ready == "1/2"` and its image in `images`.
  - `test_list_workloads_only_problems`: given healthy `2/2`, scaled to zero, not ready `1/2`, and ready `2/2` but updated `1/2`, only the last two are returned.
  - `test_list_workloads_puts_problems_first`: 200 healthy Deployments named `a-000` to `a-199` plus a broken `zzz` gives 200 entries, with `zzz` first.
  - `test_list_workloads_filters_by_namespace`: every recorded call has `field_selector == "metadata.namespace=headlamp"`.
  - `test_list_workloads_never_returns_env_values`: a container with `V1EnvVar(name="TOKEN", value="do-not-leak")` leaves `"do-not-leak"` out of `str(result)`.
  - `test_list_workloads_explains_a_missing_permission`: `ApiException(status=403)` raises `ToolError` containing `Not allowed to read`.
  - In the permissions test, add `("apps", r, "list")` for `deployments`, `statefulsets` and `daemonsets`.
- [ ] **Step 2: Run** pytest. Expected: the 6 new tests fail because `list_workloads` doesn't exist, and the permissions test fails.
- [ ] **Step 3: Implement the tool**, sorted by problem first, then namespace, kind and name. Add the `apps` rule to the ClusterRole, and a line for the tool in that file's comment table.
- [ ] **Step 4: Run** pytest. Expected: 10 passed.
- [ ] **Step 5: Commit** `Add list_workloads`

---

### Task 3: `list_volumes`

**Files:** Modify `app/main.py`, `k8s/clusterrole.yaml`, `tests/test_tools.py`, `tests/test_manifests.py`

**Interfaces:**
- Consumes: `fake`, `rbac()`, the existing `v1`
- Produces: `list_volumes(namespace: str = "") -> list[dict]`

- [ ] **Step 1: Write the tests** with `make_volume(...)` and `make_claim(...)` helpers:
  - `test_list_volumes_shows_owner_node_and_reclaim_policy`: a volume tied to `jayden2` through `kubernetes.io/hostname` gives exactly `{"claim": "uptime-kuma/uptime-kuma", "status": "Bound", "size": "2Gi", "node": "jayden2", "reclaim_policy": "Delete", "storage_class": "local-path", "volume": "pvc-1"}`.
  - `test_list_volumes_includes_a_waiting_claim`: a `Pending` claim with no volume gives `volume is None`, `status == "Pending"`, and is listed first.
  - `test_list_volumes_lists_a_bound_claim_once`: a volume plus its own bound claim gives 1 entry.
  - `test_list_volumes_handles_no_claim_and_no_node`: gives `claim is None` and `node is None`.
  - `test_list_volumes_filters_by_namespace`: covers a volume and a waiting claim in each of two namespaces.
  - Add `persistentvolumes` and `persistentvolumeclaims` to the permissions test.
- [ ] **Step 2: Run** pytest. Expected: the 5 new tests and the permissions test fail.
- [ ] **Step 3: Implement the tool.** Volumes have no namespace of their own, so filter them by `spec.claim_ref.namespace` in Python. Join several nodes with `", "`. The docstring carries the spec's notes on `Delete` and `size`. Add the two resources to the ClusterRole.
- [ ] **Step 4: Run** pytest. Expected: 15 passed.
- [ ] **Step 5: Commit** `Add list_volumes`

---

### Task 4: `list_exposed`

**Files:** Modify `app/main.py`, `k8s/clusterrole.yaml`, `tests/test_tools.py`, `tests/test_manifests.py`

**Interfaces:**
- Consumes: `fake`, `rbac()`, the existing `v1`
- Produces: `networking = client.NetworkingV1Api()`, and `list_exposed(namespace: str = "") -> list[dict]`

- [ ] **Step 1: Write the tests** with `make_ingress(...)` and `make_service(...)` helpers:
  - `test_list_exposed_ingress`: gives exactly `{"namespace": "headlamp", "via": "Ingress", "addresses": ["http://headlamp.home.lan/"], "service": "headlamp", "port": 80}`.
  - `test_list_exposed_uses_https_only_for_tls_hosts`: two hosts with TLS on one give one `https://` and one `http://` address.
  - `test_list_exposed_named_port_and_no_host`: gives `port == "http"` and `addresses == ["http://*/"]`.
  - `test_list_exposed_ingress_without_a_service`: a path whose `backend.service` is `None` gives `service is None` and `port is None`.
  - `test_list_exposed_services`: a NodePort Service gives `["any-node:32537"]`. A LoadBalancer on port 80 with two IPs gives `["192.0.2.1:80", "192.0.2.2:80"]`, and with no IP yet gives `[]`. A ClusterIP Service isn't listed.
  - Add `("", "services", "list")` and `("networking.k8s.io", "ingresses", "list")` to the permissions test.
- [ ] **Step 2: Run** pytest. Expected: the 5 new tests and the permissions test fail.
- [ ] **Step 3: Implement the tool**, sorted by namespace, then `via`, then `service` (treat `None` as `""`). For a Service, `port` is the Service port. Add the two permissions to the ClusterRole.
- [ ] **Step 4: Run** pytest. Expected: 20 passed.
- [ ] **Step 5: Commit** `Add list_exposed`

---

### Task 5: `argocd_apps`

**Files:** Modify `app/main.py`, `k8s/clusterrole.yaml`, `tests/test_tools.py`, `tests/test_manifests.py`

**Interfaces:**
- Consumes: `rbac()`
- Produces: `custom = client.CustomObjectsApi()`, `ARGOCD_NAMESPACE = "argocd"`, `_hide_logins(text: str) -> str`, and `argocd_apps(only_problems: bool = False) -> list[dict]`

The call is `custom.list_namespaced_custom_object("argoproj.io", "v1alpha1", ARGOCD_NAMESPACE, "applications", _request_timeout=API_TIMEOUT)`. It returns plain dicts (`{"items": [...]}`), so these tests replace `main.custom` directly instead of using `fake`.

- [ ] **Step 1: Write the tests** with a `make_app(...)` helper that returns a dict:
  - `test_argocd_apps_healthy`: gives `sync == "Synced"`, `health == "Healthy"`, `revision == "7f5fbef"`, `sources == ["https://github.com/jaydendh/Homelab.git kubernetes/apps/headlamp"]`, `message is None`.
  - `test_argocd_apps_only_problems`: from `Synced/Healthy`, `OutOfSync/Healthy` and `Synced/Degraded`, returns the last two.
  - `test_argocd_apps_message`: uses `status.conditions` messages when there are any. Otherwise uses `operationState.message` when its `phase` isn't `Succeeded`. A 500-character message is cut to 300.
  - `test_argocd_apps_without_status`: gives `"Unknown"` for `sync` and `health`, and `None` for `revision` and `last_sync`.
  - `test_argocd_apps_hides_logins`: `https://bob:s3cret@example.com/r.git` in both the source and a condition message leaves neither `s3cret` nor `bob` in `str(result)`, and `sources[0]` starts with `https://example.com/r.git`.
  - `test_argocd_apps_multiple_sources`: reads `spec.sources`, and uses `chart` where there is no `path`.
  - Add `("argoproj.io", "applications", "list")` to the permissions test.
- [ ] **Step 2: Run** pytest. Expected: the 6 new tests and the permissions test fail.
- [ ] **Step 3: Implement both functions.** `_hide_logins` replaces `://<anything except / @ or whitespace>@` with `://`. Hide logins before cutting to 300 characters, so a cut can't leave half a login behind. Sort problems first, then by name.
- [ ] **Step 4: Run** pytest. Expected: 26 passed.
- [ ] **Step 5: Commit** `Add argocd_apps`

---

### Task 6: Release files, docs and a live check

**Files:** Modify `k8s/deployment.yaml`, `README.md`, `CLAUDE.md`, `tests/test_tools.py`

- [ ] **Step 1: Write** `test_every_tool_is_registered_read_only`: the tool names from `asyncio.run(main.mcp.list_tools())` (use its `.tools` if it has one) equal the 4 existing and 4 new names, and each has `annotations.read_only_hint is True`. Run it. Expected: passes. Remove `annotations=READ_ONLY` from one tool to see it fail, then put it back.
- [ ] **Step 2: Set the image** in `k8s/deployment.yaml` to `ghcr.io/jaydendh/k3s-mcp:0.2.0`.
- [ ] **Step 3: Update the docs.** README: the tools table, the permissions sentence under Security, and the roadmap. In both README and `CLAUDE.md`, replace `kubectl apply -k k8s/` as the way to deploy with: build and push a new tag, merge here, then update the commit ID in `kubernetes/apps/k3s-mcp/kustomization.yaml` in the Homelab repo. `CLAUDE.md`: mark these tools done in lesson 7 as written by Claude at the owner's request, and add how to run the tests.
- [ ] **Step 4: Run everything.** `.venv\Scripts\python.exe -m pytest -q` gives 27 passed. `kubectl apply -k k8s/ --dry-run=server` accepts every object.
- [ ] **Step 5: Check against the real cluster**, read-only, with a placeholder `MCP_TOKEN`. Call all five tools and compare with `kubectl`: the number of Deployments, StatefulSets and DaemonSets; the number of volumes; every Ingress host; every Argo CD app name. Expected: they match.
- [ ] **Step 6: Commit** `Release 0.2.0: docs and image tag`

---

### Task 7: Release (router and owner, not a builder)

Each step marked **(yes)** needs the owner's explicit yes first.

- [ ] **Step 1:** Review the whole branch, then **(yes)** push it and open a pull request. The owner merges it.
- [ ] **Step 2:** Start Docker Desktop, which wasn't responding on 2026-12-19. Build `ghcr.io/jaydendh/k3s-mcp:0.2.0` from the merged `main`. Check that the image contains the pinned versions and runs as UID 1000.
- [ ] **Step 3:** Confirm the `0.2.0` tag doesn't exist yet, then **(yes)** push the image. The owner signs in to the registry if asked.
- [ ] **Step 4:** **(yes)** Open a Homelab pull request that sets the merged commit's full ID in `kubernetes/apps/k3s-mcp/kustomization.yaml`. The owner merges it.
- [ ] **Step 5:** Wait until Argo CD shows `k3s-mcp` as Synced and Healthy with 2 of 2 copies on `0.2.0`. Image downloads on some nodes have taken 10 minutes.
- [ ] **Step 6:** As `system:serviceaccount:k3s-mcp:k3s-mcp`, `kubectl auth can-i` says yes to `list deployments.apps -A` and no to `list secrets -A` and `delete pods -A`. Then call all five tools through the MCP. Claude may need to reconnect to see the new ones.
- [ ] **Step 7:** Walk the owner through the new code.

**To undo a release:** put the previous commit ID back in the Homelab file and merge.
