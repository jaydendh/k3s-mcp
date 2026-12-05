# k3s MCP — learning project

> Renamed from **opnsense-mcp** on 2026-12-03. The k3s cluster comes first; an OPNsense MCP comes later, in its own repo.

## What I'm building
An MCP (Model Context Protocol) server that lets Claude query my homelab **k3s cluster**.

- **Cluster:** k3s on 3 × OptiPlex 7040, talked to over the **Kubernetes API** with the official `kubernetes` Python client
  - While developing: my kubeconfig (`config.load_kube_config()`)
  - In the cluster: a read-only ServiceAccount (`config.load_incluster_config()`)
- **Server:** Python + FastAPI, with the official MCP Python SDK mounted inside it at `/mcp`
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
- **Check the installed library versions before giving code** (see the MCP SDK note below). Don't teach from memory of an older API.

## Lesson plan
Order changed 2026-12-03: lesson 3 comes before lesson 2, because the homelab was off. MCP plumbing first with fake data, real cluster data after.

1. ✅ **Minimal FastAPI app** — `app`, routes, uvicorn, request/response, `/healthz`
2. ⏸️ Kubernetes API with the `kubernetes` client: kubeconfig, `list_nodes()` returning my three real nodes. **Waiting on the homelab being turned on.**
3. ✅ **Mount the MCP server in FastAPI and write read-only tools**
   - ✅ Part 1: `MCPServer` created, `list_nodes()` tool returning fake data
   - ✅ Part 2: mounted at `/mcp` (lifespan + `streamable_http_app`), tested with an MCP client
   - 🔲 Later: more tools: pods, pod logs (short tail, ~100 lines), recent events
4. ✅ **Bearer token auth middleware**
5. 🔲 **Dockerfile + image on GHCR** ← **next** (needs Docker on the Mac: OrbStack or Docker Desktop)
6. **I write** the k3s manifests (ServiceAccount + ClusterRole + binding, Deployment, Service, Ingress); Claude reviews. Deployed through Argo CD.
7. Later: Argo CD sync status and Prometheus queries; write actions one at a time, each with a confirm step

## Where I'm at
_Updated 2026-12-03_

**Done:**
- Lesson 1: FastAPI app runs locally with `/`, `/hello/{name}` and `/healthz`; all return 200. Committed.
- Lesson 3 part 1: `mcp = MCPServer("k3s-mcp")` and a `list_nodes()` tool with fake data (3 nodes, one `NotReady`).
- `kubernetes` package installed; `from kubernetes import client, config` and `v1 = client.CoreV1Api()` are in `main.py`.

- Lesson 3 part 2: MCP mounted at `/mcp`; a `tools/call` for `list_nodes` returns the 3 fake nodes. Committed (`2373349`).

- Lesson 4 (2026-12-04): random token in `.env` (`MCP_TOKEN`, generated with `secrets.token_urlsafe(32)`, gitignored), read with `os.environ["MCP_TOKEN"]` (crashes at startup with `KeyError` if missing). `require_token` middleware guards only `/mcp` with `secrets.compare_digest`. Tested: `/healthz` 200 without a token; `/mcp` 401 with no / wrong token, 200 with the right one.
- **Run command is now:** `python -m uvicorn app.main:app --reload --reload-dir app --port 8000 --env-file .env`

**Next step: lesson 5 (Dockerfile + image on GHCR).** First install a Docker runtime on the Mac (OrbStack or Docker Desktop). Topics: base image (`python:3.12-slim`), layers + caching (copy `requirements.txt` and install before copying the code), `.dockerignore` (keep `.venv`, `.env`, `.git` out of the image), run as a non-root user, `EXPOSE 8000`, `CMD` with `--host 0.0.0.0` (inside a container, `127.0.0.1` isn't reachable from outside), the token passed at run time with `-e` / `--env-file`, never baked into the image.

**Learned in lesson 4:** environment variables, `KeyError`, "Address already in use" (one process per port; a crashed `--reload` server still holds it), middleware runs on every request (a bug there takes down every route, `/healthz` too), timing attacks and `compare_digest`, decorators run immediately but function bodies run when called, editors can auto-add imports that shadow your names (`from urllib import request`), reading the server terminal's traceback for a 500.

**Optional tidy-ups in `main.py`:** line 1 still says "Lesson 1"; the "This object IS your web application" comment sits above `lifespan` instead of `app = FastAPI(...)`; moving `mcp` / `mcp_app` above `lifespan` reads in order.

**When the homelab is back on (lesson 2):**
- Copy `/etc/rancher/k3s/k3s.yaml` from the k3s server to `~/.kube/config`; change `127.0.0.1` to the server's IP; `kubectl get nodes` should list 3 nodes `Ready`
- Un-comment `config.load_kube_config()`; replace the fake list with a loop over `v1.list_node().items` (name = `metadata.name`, Ready = the `status.conditions` entry with `type == "Ready"`)

**Covered so far:** what a web API is, URL parts (protocol/host/port/path), HTTP request/response, status codes, uvicorn vs FastAPI, `127.0.0.1` vs `0.0.0.0`, virtual environments, path parameters + type hints (`int` → 422 on bad input), Python dict → JSON (`True` → `true`), reading uvicorn's request log, reading a traceback (last line = what, your file's line = where), module-level setup vs per-request code, what a kubeconfig is (API server on port 6443).

## Environment
- **Mac** (Apple Silicon), project at `~/Documents/k3s-mcp`, zsh. (Previously Windows + WSL at `/mnt/c/Users/imkyo/OneDrive/Documents/opnsense-mcp`; that copy still needs the folder renamed and `git remote set-url origin https://github.com/jaydendh/k3s-mcp.git`.)
- **Python 3.12** from Homebrew (`python@3.12`), venv in `.venv`. macOS's own `python3` is 3.9: don't use it (the MCP SDK needs 3.10+).
- Every new terminal: `cd ~/Documents/k3s-mcp`, then `source .venv/bin/activate` (then `python` / `pip` work).
- Run: `python -m uvicorn app.main:app --reload --reload-dir app --port 8000 --env-file .env` (`--reload-dir app` stops reloads from changes inside `.venv`; `--env-file .env` loads `MCP_TOKEN`).
- **MCP SDK is version 2.x** (`mcp` 2.3.0). `FastMCP` was renamed: use `from mcp.server.mcpserver import MCPServer`. `stateless_http=True` goes on `streamable_http_app(...)`, not on the constructor. Most tutorials online are for 1.x.
- `kubectl` installed (Homebrew). No `~/.kube/config` yet.
- `gh` CLI installed and logged in. Node.js not installed yet (needed for MCP Inspector).
- Editor: VS Code, interpreter set to `.venv`.

## Rules for this repo
- **Public repo: never commit secrets.** No kubeconfig, no tokens in the repo. Locally: kubeconfig in `~/.kube/config`, the MCP token in `.env` (gitignored). In the cluster: a Kubernetes Secret.
- Start with **read-only** tools. Anything that changes the cluster comes later, deliberately.
- RBAC: only `get` / `list` / `watch` on what the tools need (nodes, pods, `pods/log`, events). **Never** access to `secrets`.
- Keep log output short (tail ~100 lines) so the model isn't flooded.
- Keep the MCP endpoint LAN-only; don't expose it to the internet.
- Update the "Where I'm at" section as lessons progress.
