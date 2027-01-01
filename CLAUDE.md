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
2. ✅ **Kubernetes API with the `kubernetes` client**: kubeconfig, `list_nodes()` returns my three real nodes (2026-12-10)
3. ✅ **Mount the MCP server in FastAPI and write read-only tools**
   - ✅ Part 1: `MCPServer` created, `list_nodes()` tool returning fake data
   - ✅ Part 2: mounted at `/mcp` (lifespan + `streamable_http_app`), tested with an MCP client
   - ✅ More tools: `list_pods`, `get_pod_logs` (max 100 lines), `recent_events` (2026-12-10, **written by Claude at my request**: read through it)
4. ✅ **Bearer token auth middleware**
5. ✅ **Dockerfile + image on GHCR**: runs as non-root `appuser` (UID 1000); pushed as **`ghcr.io/jaydendh/k3s-mcp:0.1.0`** (amd64, digest `sha256:1986ff8a…`), package **public** (2026-12-10)
6. ✅ **k3s manifests** in `k8s/` (2026-12-10, **written by Claude at my request**: read through them). First applied by hand with `kubectl apply -k k8s/`; since 2026-12-19 Argo CD deploys it.
7. ✅ **Argo CD + more read-only tools** (2026-12-19, **written by Claude at my request**: read through them): Argo CD deploys `k8s/`; new tools `list_workloads`, `list_volumes`, `list_exposed`, `argocd_apps`, and more in `list_nodes`. Maybe later: Prometheus; write actions one at a time, each with a confirm step

**🎉 PROJECT DONE (2026-12-10).** The k3s MCP server runs in the cluster and Claude Code connects to it. Next big thing: the OPNsense MCP, in its own repo.

## Where I'm at
_Updated 2026-12-31_

**Latest (2026-12-31, edits typed by Claude at my request):**
- The server gets the name `https://mcp.lab.crimsonbadger.org/mcp`, with the lab's Let's Encrypt certificate, so the token no longer crosses the network in plain text. The name is in `allowed_hosts` in `app/main.py` and in `k8s/ingress.yaml`; a test checks that the two match. `mcp.home.lan` stays until Claude uses the new name everywhere.
- **Not live yet** as of this update: the cluster runs `0.2.0`. Next: build and push `0.2.1`, merge, update the commit ID in the Homelab repo, then change the address in Claude.

**Earlier (2026-12-19):**
- New tools (all read-only): `list_workloads` (Deployments, StatefulSets, DaemonSets: ready/updated counts), `list_volumes` (volumes and their claims), `list_exposed` (Ingresses, NodePort and LoadBalancer Services), `argocd_apps` (sync and health of Argo CD apps). `list_nodes` now shows pressure and taints. `argocd_apps` hides logins in URLs and Helm commands in error messages.
- The repo now has tests (`tests/`) and pinned versions in `requirements.txt`. Run the tests on the Windows PC: `.venv\Scripts\python.exe -m pip install -r requirements-dev.txt` once, then `.venv\Scripts\python.exe -m pytest -q`.
- `0.2.0` is live (seen in the cluster 2026-12-31).
- **To change the server:** edit and run the tests; build and push a **new tag**; bump `image:` in `k8s/deployment.yaml`; merge here; then put the new commit's **full 40-character ID** (a short one fails) in `kubernetes/apps/k3s-mcp/kustomization.yaml` in the Homelab repo and merge that. Argo CD does the rest. Re-using a tag doesn't roll out.

**Earlier (2026-12-10, on the Windows PC):**
- **Lesson 5:** `Dockerfile` (`python:3.12-slim`, requirements before code for layer caching, `COPY app ./app`, `EXPOSE 8000`, exec-form `CMD` with `--host 0.0.0.0`) and `.dockerignore` (`.env`, `.git`, `.venv`, `__pycache__/`, `*.pyc`). Built `k3s-mcp:dev` (39s first build, then 1s cached), ran it with `-p 8000:8000 -e MCP_TOKEN=...`, `/healthz` 200, `/mcp` 401 without a token. Committed `e9ffc4f`.
- **Lesson 2 done:** cluster reachable again (see `HOMELAB-TROUBLESHOOTING.md`, local only). Real nodes: `jayden1` (control-plane, 192.168.10.245), `jayden2` (.81), `jayden3` (.132), k3s v1.36.2, **amd64**.
- **MCP tools now** (all read-only, `read_only_hint=True`): `list_nodes`, `list_pods(namespace, only_problems)`, `get_pod_logs(namespace, pod, container, lines≤100, previous)`, `recent_events(namespace, warnings_only, limit)`. Kubernetes errors become short `ToolError` messages (404/403). API calls time out after 10s.
- `main.py` loads `load_incluster_config()` first and falls back to `load_kube_config()`, so the same code works on my PC and in a pod.
- **Not committed yet** as of this update: the new `main.py`.

- **Lesson 5 done:** `RUN useradd --create-home --uid 1000 appuser` + `USER appuser` before `EXPOSE`/`CMD` (`docker run --rm k3s-mcp:dev id` → `uid=1000(appuser)`). Pushed to GHCR. Gotchas: the `gh auth token` (`gho_` OAuth token) uploaded layers but got **403 on the manifest**; a **classic PAT** with `write:packages` worked (stored by `docker login`, never in the repo). Checked the image: only `requirements.txt` + `app/`, no `.env`. Package made **public**, so k3s needs no `imagePullSecret`. Not yet linked to the repo.

- **Lesson 6 done:** running in namespace `k3s-mcp` as image **`0.1.1`**, reachable at `http://mcp.home.lan/mcp` (DNS host override on OPNsense → 192.168.10.245, Traefik Ingress). RBAC checked with `kubectl auth can-i --as=system:serviceaccount:k3s-mcp:k3s-mcp`. The `k3s-mcp-token` Secret was created with kubectl and is **not in Git**. Claude connected with `claude mcp add --scope user --transport http k3s http://mcp.home.lan/mcp --header "Authorization: Bearer ..."` (user scope, so the token lives in `~/.claude.json`, never in the repo).
- **Gotcha:** through the Ingress, the MCP SDK returned **421 Misdirected Request** (`Invalid Host header: mcp.home.lan`). Its DNS-rebinding protection only allows localhost by default. Fixed with `TransportSecuritySettings(allowed_hosts=[...])` in `main.py` (0.1.1).

---
_Older notes (2026-12-03):_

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

**Windows PC (second machine)**, project at `C:\Users\imkyo\OneDrive\Documents\opnsense-mcp` (remote already set to `k3s-mcp`):
- Use **PowerShell** for Python work: `.venv\Scripts\python.exe -m uvicorn app.main:app --reload --reload-dir app --port 8000 --env-file .env` (venv activation is blocked by the execution policy, so call the venv's `python.exe` directly).
- Its own `.env` (create with `Out-File -Encoding ascii`; PowerShell 5.1 `>` writes UTF-16).
- `kubectl` comes from Docker Desktop; kubeconfig at `%USERPROFILE%\.kube\config` → `https://192.168.10.245:6443`. Reaches the homelab through **Tailscale** (OPNsense subnet router).
- WSL + Docker Desktop 4.39 hang sometimes: `wsl --shutdown --force`, then restart Docker Desktop. Docker Desktop update still pending.

## Rules for this repo
- **Public repo: never commit secrets.** No kubeconfig, no tokens in the repo. Locally: kubeconfig in `~/.kube/config`, the MCP token in `.env` (gitignored). In the cluster: a Kubernetes Secret.
- Start with **read-only** tools. Anything that changes the cluster comes later, deliberately.
- RBAC: only `get` / `list` / `watch` on what the tools need (nodes, pods, `pods/log`, events). **Never** access to `secrets`.
- Keep log output short (tail ~100 lines) so the model isn't flooded.
- Keep the MCP endpoint LAN-only; don't expose it to the internet.
- Update the "Where I'm at" section as lessons progress.
