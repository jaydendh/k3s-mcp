# k3s-mcp

An **MCP server for my homelab Kubernetes (k3s) cluster**. It lets an AI assistant like Claude look at the cluster and answer questions such as "is anything wrong with my cluster?" or "why does this pod keep restarting?" by calling real, read-only tools against the Kubernetes API.

> 🚧 **Work in progress, and a learning project.** I'm building it step by step to learn Python, FastAPI, MCP and the Kubernetes API. Right now the server runs locally (or in Docker) against my real cluster; deploying it into the cluster comes next.

## What is MCP?
The [Model Context Protocol](https://modelcontextprotocol.io) is an open standard that lets AI assistants use external tools. An MCP server describes the tools it offers (name, description, inputs); the AI decides when to call them and gets structured results back.

## What it does
The AI connects to this server over HTTP and can call tools like:

| Tool | What it answers | Status |
|------|-----------------|--------|
| `list_nodes` | Which nodes are in the cluster: Ready/NotReady (with the reason), roles, IP, k3s version | ✅ Real data |
| `list_pods` | What's running (one namespace or all): phase, ready count, restarts, waiting reason (e.g. `CrashLoopBackOff`), node. `only_problems=true` filters to unhealthy pods | ✅ Real data |
| `get_pod_logs` | The last lines of a pod's logs (max 100), optionally from the previous crashed run | ✅ Real data |
| `recent_events` | Recent events, newest first, warnings only by default (the first place to look when something breaks) | ✅ Real data |
| Argo CD sync status, Prometheus queries | Is GitOps in sync? What do the metrics say? | 🔲 Later |

## What it's for
- **Troubleshooting from a chat:** ask the AI what's wrong instead of running a string of `kubectl` commands by hand.
- **A quick health check** of the homelab: nodes, failing pods, recent warnings.
- **Learning:** it covers FastAPI, MCP, the Kubernetes API, RBAC, containers and GitOps end to end. It's also CKA practice.

## How it works
```
Claude ──HTTP──► Traefik Ingress (k3s) ──► Service ──► FastAPI pod :8000 ──HTTPS──► Kubernetes API server :6443
```
- **Python + FastAPI** web app, with the official **MCP Python SDK** mounted at `/mcp` (Streamable HTTP)
- The official **`kubernetes` Python client** talks to the cluster: a kubeconfig while developing, a read-only ServiceAccount when running in the cluster
- `/healthz` endpoint for Kubernetes health checks
- Deployed as a container image from GHCR to the same k3s cluster, with the manifests in [`k8s/`](k8s/)

## Security
- **Read-only first.** Any tool that changes the cluster comes later, one at a time, with a confirm step.
- **Least privilege:** the in-cluster ServiceAccount only gets `list` on nodes, pods and events, and `get` on pod logs. **No access to Secrets.**
- **Locked-down pod:** non-root, read-only root filesystem, all Linux capabilities dropped.
- **Bearer-token auth** on the MCP endpoint, and it's reachable on my LAN only, never the internet.
- No kubeconfigs or tokens in this repo.

## Run it locally
Needs Python 3.10+ (I use 3.12).

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --reload-dir app --port 8000
```

Then open `http://127.0.0.1:8000/healthz` (should return `{"ok": true}`) or `http://127.0.0.1:8000/docs`.

## Roadmap
1. ✅ FastAPI app with `/healthz`
2. ✅ MCP server mounted in FastAPI, first tool (`list_nodes`), tested with an MCP client
3. ✅ Real data from the Kubernetes API, plus `list_pods`, `get_pod_logs`, `recent_events`
4. ✅ Bearer-token auth
5. ✅ Non-root container image on GHCR: `ghcr.io/jaydendh/k3s-mcp`
6. ✅ Kubernetes manifests in [`k8s/`](k8s/) (ServiceAccount, read-only ClusterRole, Deployment, Service, Ingress), running in the cluster at `mcp.home.lan` and connected to Claude Code

**✅ Done (2026-12-10):** the k3s MCP server works end to end.

Maybe later:
- Hand the `k8s/` folder to Argo CD (it was applied by hand with `kubectl apply -k k8s/`)
- More read-only tools: Services, Ingresses, Argo CD sync status, Prometheus queries

Part of my homelab: [jaydendh/Homelab](https://github.com/jaydendh/Homelab).
