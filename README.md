# k3s-mcp

An **MCP server for my homelab Kubernetes (k3s) cluster**. It lets an AI assistant like Claude look at the cluster and answer questions such as "is anything wrong with my cluster?" or "why does this pod keep restarting?" by calling real, read-only tools against the Kubernetes API.

> 🚧 **Work in progress, and a learning project.** I'm building it step by step to learn Python, FastAPI, MCP and the Kubernetes API. Right now the server runs locally and its first tool returns sample data; the real cluster connection comes next.

## What is MCP?
The [Model Context Protocol](https://modelcontextprotocol.io) is an open standard that lets AI assistants use external tools. An MCP server describes the tools it offers (name, description, inputs); the AI decides when to call them and gets structured results back.

## What it does
The AI connects to this server over HTTP and can call tools like:

| Tool | What it answers | Status |
|------|-----------------|--------|
| `list_nodes` | Which nodes are in the cluster, and is each one Ready? | 🟡 Built with sample data; real data next |
| `list_pods` | What's running in a namespace, its phase, restarts and node | 🔲 Planned |
| `get_pod_logs` | The last ~100 lines of a pod's logs | 🔲 Planned |
| `recent_events` | Recent warnings and events in a namespace (the first place to look when something breaks) | 🔲 Planned |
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
- Planned deployment: container image on GHCR, deployed to the same k3s cluster by **Argo CD**

## Security
- **Read-only first.** Any tool that changes the cluster comes later, one at a time, with a confirm step.
- **Least privilege:** the in-cluster ServiceAccount only gets `get` / `list` / `watch` on nodes, pods, pod logs and events. **No access to Secrets.**
- **Bearer-token auth** on the MCP endpoint (planned), and it's reachable on my LAN only, never the internet.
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
2. 🟡 MCP server mounted in FastAPI, first tool (`list_nodes`) with sample data, tested in MCP Inspector
3. 🔲 Real data from the Kubernetes API, then more read-only tools
4. 🔲 Bearer-token auth
5. 🔲 Dockerfile + image on GHCR
6. 🔲 Kubernetes manifests (ServiceAccount, RBAC, Deployment, Service, Ingress), deployed by Argo CD
7. 🔲 Argo CD + Prometheus tools; careful write actions later

Part of my homelab: [jaydendh/Homelab](https://github.com/jaydendh/Homelab).
