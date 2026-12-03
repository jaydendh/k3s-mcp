# k3s MCP — learning project

> Renamed from **opnsense-mcp** on 2026-12-03. The k3s cluster comes first; an OPNsense MCP comes later, in its own repo.

## What I'm building
An MCP (Model Context Protocol) server that lets Claude query my homelab **k3s cluster**.

- **Cluster:** k3s on 3 × OptiPlex 7040, talked to over the **Kubernetes API** with the official `kubernetes` Python client
  - While developing: my kubeconfig (`config.load_kube_config()`)
  - In the cluster: a read-only ServiceAccount (`config.load_incluster_config()`)
- **Server:** Python + FastAPI, with the official MCP Python SDK (`FastMCP`) mounted inside it at `/mcp`
- **Hosting:** container image, deployed to the same **k3s** cluster through Argo CD (Traefik ingress)
- **Client:** Claude Code / Claude Desktop connecting over HTTP with a bearer token

Target architecture:
```
Claude ──HTTP──► Traefik Ingress (k3s) ──► Service ──► FastAPI pod :8000 ──HTTPS──► Kubernetes API server :6443
```

## How I want to learn (read this first, Claude)
- **I'm new to FastAPI.** Go slow, one small piece at a time.
- **I type the code myself.** Explain a few lines, let me write them, then move on. Don't dump whole files on me.
- **Explain the networking too** — requests, ports, HTTP, TCP, how traffic flows through k3s.
- **I write the Kubernetes manifests myself** (ServiceAccount, ClusterRole, Deployment, Service, Secret, Ingress). Claude reviews them, doesn't write them for me.
- Plain language. Define terms the first time they come up.
- Short checks/questions are welcome to make sure things stuck.
- This doubles as **CKA practice** (RBAC, ServiceAccounts, the Kubernetes API): point out where something is on the exam.

## Lesson plan
1. **Minimal FastAPI app** — `app`, routes, uvicorn, request/response, `/healthz`  ← **current**
2. Kubernetes API with the `kubernetes` client: what the API server is, kubeconfig and how it authenticates, `list_nodes()` returning my three nodes
3. Mount the MCP server in FastAPI and write read-only tools: nodes, pods, pod logs (short tail, ~100 lines), recent events
4. Bearer token auth middleware
5. Dockerfile + build/push image (GHCR)
6. **I write** the k3s manifests (ServiceAccount + ClusterRole + binding, Deployment, Service, Ingress); Claude reviews. Deployed through Argo CD.
7. Later: Argo CD sync status and Prometheus queries; write actions one at a time, each with a confirm step

## Where I'm at
- Lesson 1 in progress. (The FastAPI part is the same as before the switch from OPNsense.)
- Covered so far: what a web API is, URL parts (protocol/host/port/path), HTTP request/response, status codes, uvicorn vs FastAPI, `127.0.0.1` vs `0.0.0.0`.
- **Next step:** create `app/practice.py` and type the first two lines (`from fastapi import FastAPI`, `app = FastAPI()`), then add a first route and run it.
- Open question to answer: in `https://<k3s-server>:6443/api/v1/nodes`, which part is the host, the port, and the path?
- `app/main.py` is Claude's example file for reference; it has a `TODO(human)` for a `/healthz` route.
- Git/GitHub set up (repo is **public**). Still to do: set `git config --global user.email`.

## Environment
- Windows 11, but I run commands in **WSL (Ubuntu) bash** from `/mnt/c/Users/imkyo/OneDrive/Documents/opnsense-mcp`. Give terminal commands in bash.
  - After the rename: rename the local folder to `k3s-mcp` and run `git remote set-url origin https://github.com/jaydendh/k3s-mcp.git`.
- Python 3.12. uvicorn isn't on PATH on the Windows side → use `python -m uvicorn app.main:app --reload --port 8000`.
- `gh` CLI installed and logged in inside WSL.
- `kubectl` and a kubeconfig for the k3s cluster are needed from lesson 2.

## Rules for this repo
- **Public repo: never commit secrets.** No kubeconfig, no tokens in the repo. Locally: kubeconfig in `~/.kube/config`, the MCP token in `.env` (gitignored). In the cluster: a Kubernetes Secret.
- Start with **read-only** tools. Anything that changes the cluster comes later, deliberately.
- RBAC: only `get` / `list` / `watch` on what the tools need (nodes, pods, `pods/log`, events). **Never** access to `secrets`.
- Keep log output short (tail ~100 lines) so the model isn't flooded.
- Keep the MCP endpoint LAN-only; don't expose it to the internet.
- Update the "Where I'm at" section as lessons progress.
