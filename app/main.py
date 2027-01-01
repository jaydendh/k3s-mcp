# k3s MCP server: lets Claude look at my homelab k3s cluster (read-only).
#
# Run it from the project folder with:
#   python -m uvicorn app.main:app --reload --reload-dir app --port 8000 --env-file .env
#
# "app.main:app" means: in the package "app", open the module "main.py",
# and use the variable named "app" inside it.

import os
import re
import secrets
from contextlib import asynccontextmanager

import urllib3
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from kubernetes import client, config
from kubernetes.client.rest import ApiException
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

MCP_TOKEN = os.environ["MCP_TOKEN"]  # Get the MCP token from an environment variable

# --- Kubernetes connection (runs once, at startup) -------------------------
# Inside the cluster, a pod uses its ServiceAccount token (in-cluster config).
# On my PC there is no such token, so fall back to ~/.kube/config.
try:
    config.load_incluster_config()
except config.ConfigException:
    config.load_kube_config()

v1 = client.CoreV1Api()  # Kubernetes API client for core resources (nodes, pods, events)
apps = client.AppsV1Api()  # ...and for Deployments, StatefulSets and DaemonSets
networking = client.NetworkingV1Api()  # ...and for Ingresses
custom = client.CustomObjectsApi()  # ...and for custom resources (Argo CD Applications)

API_TIMEOUT = 10        # seconds per try; the client tries up to 4 times, so a silent server takes ~40s
MAX_LOG_LINES = 100     # never send more than this many log lines to the model
MAX_ITEMS = 200         # cap on items (nodes, pods, events...) returned in one call
ARGOCD_NAMESPACE = "argocd"  # Argo CD keeps its Application objects in this namespace

# Every tool is read-only; this hint tells MCP clients it changes nothing.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)

# The two kinds of failure when calling the Kubernetes API. ApiException: the API answered
# with an error (403, 404...). HTTPError (from urllib3): it never answered (timeout, refused).
API_ERRORS = (ApiException, urllib3.exceptions.HTTPError)

# --- MCP server -------------------------------------------------------------
mcp = MCPServer("k3s-mcp")

# DNS-rebinding protection: only answer requests whose Host header is a name
# this server is really reached by. Without this, the SDK allows only localhost,
# and requests through Traefik (Host: mcp.lab.crimsonbadger.org) get
# 421 Misdirected Request. Each name in k8s/ingress.yaml has to be here too.
SECURITY = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=[
        "mcp.lab.crimsonbadger.org",    # through Traefik, over https (port 443, so no ":port")
        "mcp.home.lan",    # the old name, over http (port 80)
        "127.0.0.1:*",     # my PC and kubectl port-forward
        "localhost:*",
        "[::1]:*",
    ],
    # allowed_origins stays empty: Claude sends no Origin header (that check
    # passes), while a browser page on another site is refused.
)

mcp_app = mcp.streamable_http_app(stateless_http=True, transport_security=SECURITY)


@asynccontextmanager
async def lifespan(app):
    async with mcp.session_manager.run():
        yield


# This object IS your web application. Every route you add hangs off it.
app = FastAPI(title="k3s MCP", lifespan=lifespan)


@app.middleware("http")
async def require_token(request: Request, call_next):
    if request.url.path.startswith("/mcp"):
        auth = request.headers.get("authorization", "")
        if not secrets.compare_digest(auth, f"Bearer {MCP_TOKEN}"):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return await call_next(request)  # Call the next middleware or route handler


# --- Plain web routes ------------------------------------------------------
# A "route": when someone sends GET /  ...run this function.
# Whatever you return (a dict here) FastAPI turns into JSON automatically.
@app.get("/")
def root():
    return {"service": "k3s-mcp", "status": "ok"}


# A route can take a "path parameter". The {name} in the URL is passed
# into the function, and the type hint (str) tells FastAPI to validate it.
# Try: http://localhost:8000/hello/jayden
@app.get("/hello/{name}")
def hello(name: str):
    return {"message": f"Hello, {name}!"}


# Health check for Kubernetes probes. Deliberately does NOT call the
# Kubernetes API: if the API is briefly down, this pod should not be killed.
@app.get("/healthz")
def healthz():
    return {"ok": True}


# --- Helpers ---------------------------------------------------------------
def _api_error(e: ApiException | urllib3.exceptions.HTTPError, what: str) -> ToolError:
    """Turn a Kubernetes API error into a short message the model can act on.

    An error that is not an ApiException means the API never answered. Its text holds
    internal addresses, so it is not repeated here.
    """
    if not isinstance(e, ApiException):
        return ToolError(
            f"The Kubernetes API could not be reached while reading {what}: it did not answer "
            "or refused the connection. The cluster's control plane may be down."
        )
    if e.status == 404:
        return ToolError(f"{what} not found.")
    if e.status == 403:
        return ToolError(f"Not allowed to read {what} (RBAC: missing get/list permission).")
    return ToolError(f"Kubernetes API error reading {what}: {e.status} {e.reason}")


# Longest text _hide_logins looks at. The patterns below are bounded on purpose:
# without these limits a very long message made the matching take minutes.
MAX_TEXT = 2000

# When a Helm chart fails, Argo CD's error contains the whole command in backticks,
# including values like --set adminPassword=... Everything from "`helm " up to the
# "` failed" that ends the command is dropped (or to the end of the text if it was cut off).
HELM_COMMAND = re.compile(r"`helm .*?(?=` failed|\Z)", re.DOTALL)

# A login inside a URL: "://user:password@", "://token@" and also a single slash
# ("https:/user:pw@host"). With "user:", the password may hold "/" or "@" and runs to
# the last "@"; the (?!...) keeps a plain "host:8443/path" (a port) from counting as a login.
URL_LOGIN = re.compile(
    r""":(/+)(?:[^\s/:@\[]+:(?!\d{1,5}(?:[/?#\s'"`,;)]|\Z))\S*@|[^/\s]*@)"""
)

# A secret in the query of a URL, like ?private_token=abc or &sig=abc. The name is
# kept and the value is replaced with ***.
URL_TOKEN = re.compile(
    r"""([?&][^=&\s]{0,40}(?:token|pass|pwd|secret|sig|key|credential|auth|jwt)[^=&\s]{0,40}=)[^&\s'"`]+""",
    re.IGNORECASE,
)


def _hide_logins(text: str) -> str:
    """Remove secrets from an error message or URL before it is returned.

    Removes: the whole Helm command Argo CD quotes in an error (its --set values can be
    secrets), "user:password@" or "token@" inside URLs (the password may contain "/" or
    "@"), and the values of secret-looking query parameters (?token=, &sig=, ...).
    The text is cut to MAX_TEXT characters first, dropping the last word, which could be
    half a login. Text that is not a login (git@github.com:a/b, a port, a digest) stays.
    """
    text = HELM_COMMAND.sub("`helm ...", text)
    if len(text) > MAX_TEXT:
        # Drop the last, cut-off word too: it could be half a login.
        text = re.sub(r"\S+\Z", "", text[:MAX_TEXT])
    text = URL_LOGIN.sub(r":\1", text)
    return URL_TOKEN.sub(r"\1***", text)


def _short_revision(revision) -> str:
    """Shorten a full 40-character commit ID to 7 characters. Anything else stays as it is.

    A Helm chart's revision is a version like "45.10.12": cutting it would make it wrong.
    """
    revision = str(revision)
    if len(revision) == 40 and all(c in "0123456789abcdefABCDEF" for c in revision):
        return revision[:7]
    return revision


def _age(ts) -> str | None:
    """ISO timestamp string, or None if Kubernetes didn't set one."""
    return ts.isoformat() if ts else None


# --- MCP tools (all read-only) ----------------------------------------------
@mcp.tool(annotations=READ_ONLY)
def list_nodes() -> list[dict]:
    """List the nodes in my k3s cluster: name, Ready/NotReady, roles, IP and k3s version.

    schedulable: only means "not cordoned". A node can be schedulable and still
    refuse pods because of a taint, so check taints too.
    pressure: the resource problems the node reports right now, e.g. ["DiskPressure"].
    Empty means none (or the node stopped reporting).
    taints: what keeps pods away, as "key=value:effect" (or "key:effect" with no value).
    """
    try:
        nodes = v1.list_node(_request_timeout=API_TIMEOUT).items
    except API_ERRORS as e:
        raise _api_error(e, "nodes")

    result = []
    for node in nodes:
        # "Ready" is one entry in the node's list of conditions, not a field.
        # Its status is the TEXT "True", "False" or "Unknown". Only "True" is healthy.
        status = "NotReady"
        reason = None
        for condition in node.status.conditions or []:
            if condition.type == "Ready":
                status = "Ready" if condition.status == "True" else "NotReady"
                reason = None if condition.status == "True" else condition.message
        # Pressure conditions are only a problem when their status is the TEXT "True".
        # "Unknown" (a node that stopped reporting) is not listed: it shows as NotReady.
        pressure = [
            c.type
            for c in node.status.conditions or []
            if c.type in ("DiskPressure", "MemoryPressure", "PIDPressure") and c.status == "True"
        ]
        taints = [
            f"{t.key}={t.value}:{t.effect}" if t.value else f"{t.key}:{t.effect}"
            for t in node.spec.taints or []
        ]
        labels = node.metadata.labels or {}
        roles = [k.split("/", 1)[1] for k in labels if k.startswith("node-role.kubernetes.io/")]
        internal_ip = next(
            (a.address for a in node.status.addresses or [] if a.type == "InternalIP"), None
        )
        result.append(
            {
                "name": node.metadata.name,
                "status": status,
                "reason": reason,
                "roles": roles or ["worker"],
                "internal_ip": internal_ip,
                "kubelet_version": node.status.node_info.kubelet_version,
                "schedulable": not node.spec.unschedulable,
                "pressure": pressure,
                "taints": taints,
            }
        )
    return result[:MAX_ITEMS]


@mcp.tool(annotations=READ_ONLY)
def list_pods(namespace: str = "", only_problems: bool = False) -> list[dict]:
    """List pods with their phase, readiness, restart count and node.

    namespace: a namespace name, or leave empty for all namespaces.
    only_problems: if true, only return pods that are not Running/Succeeded,
    are not fully ready, or have restarted.
    """
    try:
        if namespace:
            pods = v1.list_namespaced_pod(namespace, _request_timeout=API_TIMEOUT).items
        else:
            pods = v1.list_pod_for_all_namespaces(_request_timeout=API_TIMEOUT).items
    except API_ERRORS as e:
        raise _api_error(e, f"pods in namespace '{namespace}'" if namespace else "pods")

    result = []
    for pod in pods:
        statuses = pod.status.container_statuses or []
        ready = sum(1 for c in statuses if c.ready)
        restarts = sum(c.restart_count for c in statuses)
        # Why a container is unhappy, e.g. CrashLoopBackOff or ImagePullBackOff.
        waiting = [
            c.state.waiting.reason
            for c in statuses
            if c.state and c.state.waiting and c.state.waiting.reason
        ]
        phase = pod.status.phase
        healthy = phase in ("Running", "Succeeded") and (ready == len(statuses) or phase == "Succeeded")
        if only_problems and healthy and restarts == 0:
            continue
        result.append(
            {
                "namespace": pod.metadata.namespace,
                "name": pod.metadata.name,
                "phase": phase,
                "ready": f"{ready}/{len(statuses)}",
                "restarts": restarts,
                "waiting_reason": waiting[0] if waiting else None,
                "node": pod.spec.node_name,
                "started": _age(pod.status.start_time),
            }
        )
    return result[:MAX_ITEMS]


@mcp.tool(annotations=READ_ONLY)
def get_pod_logs(
    namespace: str,
    pod: str,
    container: str = "",
    lines: int = 50,
    previous: bool = False,
) -> str:
    """Get the last lines of a pod's logs (at most 100).

    container: needed only if the pod has more than one container.
    previous: true = logs from the last crashed run (useful for CrashLoopBackOff).
    """
    lines = max(1, min(lines, MAX_LOG_LINES))
    try:
        logs = v1.read_namespaced_pod_log(
            name=pod,
            namespace=namespace,
            container=container or None,
            tail_lines=lines,
            previous=previous,
            _request_timeout=API_TIMEOUT,
        )
    except API_ERRORS as e:
        # A connection error has no status, so only an ApiException can be a 400.
        if isinstance(e, ApiException) and e.status == 400:
            # Usually: multiple containers and none chosen, or no previous run.
            raise ToolError(f"Could not read logs: {e.body}")
        raise _api_error(e, f"pod '{namespace}/{pod}'")
    return logs or "(no log output)"


@mcp.tool(annotations=READ_ONLY)
def recent_events(namespace: str = "", warnings_only: bool = True, limit: int = 30) -> list[dict]:
    """Recent cluster events, newest first. The first place to look when something breaks.

    namespace: a namespace name, or leave empty for all namespaces.
    warnings_only: true = only Warning events (default), false = include Normal events.
    """
    limit = max(1, min(limit, MAX_ITEMS))
    selector = "type=Warning" if warnings_only else None
    try:
        if namespace:
            events = v1.list_namespaced_event(
                namespace, field_selector=selector, _request_timeout=API_TIMEOUT
            ).items
        else:
            events = v1.list_event_for_all_namespaces(
                field_selector=selector, _request_timeout=API_TIMEOUT
            ).items
    except API_ERRORS as e:
        raise _api_error(e, "events")

    def when(ev):
        # Events carry their time in different fields depending on who created them.
        return ev.last_timestamp or ev.event_time or ev.metadata.creation_timestamp

    events = [e for e in events if when(e)]
    events.sort(key=when, reverse=True)
    return [
        {
            "time": _age(when(ev)),
            "type": ev.type,
            "reason": ev.reason,
            "object": f"{ev.involved_object.kind}/{ev.involved_object.name}",
            "namespace": ev.metadata.namespace,
            "message": (ev.message or "")[:300],
            "count": ev.count,
        }
        for ev in events[:limit]
    ]


@mcp.tool(annotations=READ_ONLY)
def list_workloads(namespace: str = "", only_problems: bool = False) -> list[dict]:
    """Which apps are running as wanted? Lists Deployments, StatefulSets and DaemonSets.

    ready: "1/2" = 1 pod is ready out of the 2 wanted.
    updated: "1/2" = 1 pod runs the newest version out of the 2 wanted. Lower than
    wanted during a rollout, or when a rollout is stuck.
    old_pods: how many pods still run the previous version. Kubernetes starts the new
    pod before it removes the old one, so with one copy a broken new version leaves the
    old pod running: ready "1/1" and updated "1/1" can still be a problem. Only old_pods
    shows it (1 here). It is 0 when every pod runs the newest version.
    A workload is a problem when ready or updated is below the wanted number, or when
    old_pods is above 0.
    Scaled to zero is "0/0" and healthy. Problems are listed first.
    namespace: a namespace name, or leave empty for all namespaces.
    only_problems: if true, leave out the healthy workloads.
    """
    # Narrow to one namespace with a field selector on the all-namespaces call.
    selector = f"metadata.namespace={namespace}" if namespace else None
    in_ns = f" in namespace '{namespace}'" if namespace else ""

    result = []
    for kind, resource, list_all in (
        ("Deployment", "deployments", apps.list_deployment_for_all_namespaces),
        ("StatefulSet", "statefulsets", apps.list_stateful_set_for_all_namespaces),
        ("DaemonSet", "daemonsets", apps.list_daemon_set_for_all_namespaces),
    ):
        try:
            items = list_all(field_selector=selector, _request_timeout=API_TIMEOUT).items
        except API_ERRORS as e:
            # Name the resource that was denied, so the missing permission is clear.
            raise _api_error(e, f"{resource}{in_ns}")
        for item in items:
            status = item.status
            # A DaemonSet wants one pod per matching node, so its counts have other names.
            # Kubernetes leaves a count out (None) when it is zero, so "or 0".
            if kind == "DaemonSet":
                wanted = status.desired_number_scheduled or 0
                ready = status.number_ready or 0
                updated = status.updated_number_scheduled or 0
                total = status.current_number_scheduled or 0
            else:
                # spec.replicas defaults to 1 when it isn't set.
                wanted = 1 if item.spec.replicas is None else item.spec.replicas
                ready = status.ready_replicas or 0
                updated = status.updated_replicas or 0
                total = status.replicas or 0
            # Pods that exist but are not on the newest version (never below 0).
            old_pods = max(total - updated, 0)
            problem = ready < wanted or updated < wanted or old_pods > 0
            if only_problems and not problem:
                continue
            # Image names only: never the env values or arguments of the container.
            images = [c.image for c in item.spec.template.spec.containers or []]
            result.append(
                {
                    "namespace": item.metadata.namespace,
                    "kind": kind,
                    "name": item.metadata.name,
                    "ready": f"{ready}/{wanted}",
                    "updated": f"{updated}/{wanted}",
                    "old_pods": old_pods,
                    "images": images,
                    "_problem": problem,
                }
            )
    # Problems first, so the cap below can never hide one.
    result.sort(key=lambda w: (not w["_problem"], w["namespace"], w["kind"], w["name"]))
    for w in result:
        del w["_problem"]
    return result[:MAX_ITEMS]


@mcp.tool(annotations=READ_ONLY)
def list_volumes(namespace: str = "") -> list[dict]:
    """Where is my data? Lists persistent volumes with the claim that uses each one.

    claim: "namespace/name" of the app's storage request, or null if the volume was never claimed.
    status "Released" means that claim was deleted and the volume was left behind: the
    claim name shown is the old one and no longer exists.
    node: the node the data is tied to, or null when the volume doesn't name one
    (some volume types work from any node).
    reclaim_policy: what happens to the data when the claim is deleted.
    "Delete" ERASES the data with the claim; "Retain" keeps it.
    size: what was requested, not a limit and not the space in use.
    volume: the volume's name, or null for a claim still waiting for one (Pending).
    Claims that are not Bound (Pending, Lost) are listed first.
    namespace: a namespace name, or leave empty for all namespaces.
    """
    in_ns = f" in namespace '{namespace}'" if namespace else ""
    selector = f"metadata.namespace={namespace}" if namespace else None

    # Volumes belong to the cluster, not to a namespace, so they can't be narrowed
    # here. They are filtered below by the namespace of their claim.
    try:
        volumes = v1.list_persistent_volume(_request_timeout=API_TIMEOUT).items
    except API_ERRORS as e:
        # Name the resource that was denied, so the missing permission is clear.
        raise _api_error(e, "persistentvolumes")
    try:
        claims = v1.list_persistent_volume_claim_for_all_namespaces(
            field_selector=selector, _request_timeout=API_TIMEOUT
        ).items
    except API_ERRORS as e:
        raise _api_error(e, f"persistentvolumeclaims{in_ns}")

    # A claim that is Bound is already shown through its volume, so only the
    # others get their own entry. These are the ones waiting for storage.
    waiting = []
    for claim in claims:
        if claim.status.phase == "Bound":
            continue
        # The selector already narrowed the list; checking again keeps the result right
        # even if a server ignores it.
        if namespace and claim.metadata.namespace != namespace:
            continue
        requests = claim.spec.resources.requests if claim.spec.resources else None
        waiting.append(
            {
                "claim": f"{claim.metadata.namespace}/{claim.metadata.name}",
                "status": claim.status.phase,
                "size": (requests or {}).get("storage"),
                "node": None,
                "reclaim_policy": None,
                "storage_class": claim.spec.storage_class_name,
                "volume": None,
            }
        )
    waiting.sort(key=lambda w: w["claim"])

    bound = []
    for pv in volumes:
        ref = pv.spec.claim_ref
        if namespace and (ref is None or ref.namespace != namespace):
            continue
        # The node is stored as a rule ("hostname is one of ..."). Join several with ", ".
        nodes = []
        required = pv.spec.node_affinity.required if pv.spec.node_affinity else None
        for term in (required.node_selector_terms if required else None) or []:
            for expr in term.match_expressions or []:
                if expr.key == "kubernetes.io/hostname":
                    nodes.extend(expr.values or [])
        bound.append(
            {
                "claim": f"{ref.namespace}/{ref.name}" if ref else None,
                "status": pv.status.phase,
                "size": (pv.spec.capacity or {}).get("storage"),
                "node": ", ".join(nodes) or None,
                "reclaim_policy": pv.spec.persistent_volume_reclaim_policy,
                "storage_class": pv.spec.storage_class_name,
                "volume": pv.metadata.name,
            }
        )
    # Volumes by claim name; volumes that were never claimed go last.
    bound.sort(key=lambda v: (v["claim"] is None, v["claim"] or "", v["volume"]))
    return (waiting + bound)[:MAX_ITEMS]


@mcp.tool(annotations=READ_ONLY)
def list_exposed(namespace: str = "") -> list[dict]:
    """How is each app reached from outside the cluster? Lists Ingresses, NodePort and LoadBalancer Services.

    via: Ingress, LoadBalancer or NodePort.
    addresses: for an Ingress, the URLs (https only where the Ingress has TLS for that host).
    "http://*/" means any hostname. For a LoadBalancer, "ip:port" or "hostname:port" (an empty list means no
    address was given yet). "any-node:<port>" means the port is open on every node's IP.
    service, port: where the traffic goes. service is null if an Ingress path points at
    something other than a Service. port is a number, or a name.
    Services that are reachable only inside the cluster (ClusterIP) are not listed.
    This reads Ingress objects only, not Traefik's own IngressRoute objects.
    Apps exposed only through Traefik's own IngressRoute objects are not listed here.
    namespace: a namespace name, or leave empty for all namespaces.
    """
    in_ns = f" in namespace '{namespace}'" if namespace else ""
    selector = f"metadata.namespace={namespace}" if namespace else None

    # Name the resource that was denied, so the missing permission is clear.
    try:
        ingresses = networking.list_ingress_for_all_namespaces(
            field_selector=selector, _request_timeout=API_TIMEOUT
        ).items
    except API_ERRORS as e:
        raise _api_error(e, f"ingresses{in_ns}")
    try:
        services = v1.list_service_for_all_namespaces(
            field_selector=selector, _request_timeout=API_TIMEOUT
        ).items
    except API_ERRORS as e:
        raise _api_error(e, f"services{in_ns}")

    result = []
    for ingress in ingresses:
        tls = ingress.spec.tls or []

        def scheme(host):
            # A tls entry with no hosts list covers every host of the Ingress.
            secure = any(not t.hosts or host in t.hosts for t in tls)
            return "https" if secure else "http"

        def entry(path_host, path, backend):
            service = backend.service if backend else None
            port = service.port if service else None
            return {
                "namespace": ingress.metadata.namespace,
                "via": "Ingress",
                "addresses": [f"{scheme(path_host)}://{path_host or '*'}{path or '/'}"],
                "service": service.name if service else None,
                # A port has either a number or a name.
                "port": (port.number or port.name) if port else None,
            }

        # Traffic that matches no rule goes to the default backend, if there is one.
        if ingress.spec.default_backend:
            result.append(entry(None, "/", ingress.spec.default_backend))
        for rule in ingress.spec.rules or []:
            if not rule.http:  # a rule with no paths has nothing to show
                continue
            for p in rule.http.paths or []:
                result.append(entry(rule.host, p.path, p.backend))

    for svc in services:
        if svc.spec.type not in ("NodePort", "LoadBalancer"):
            continue  # ClusterIP is only reachable inside the cluster
        for port in svc.spec.ports or []:
            if svc.spec.type == "NodePort":
                addresses = [f"any-node:{port.node_port}"]
            else:
                # The address is an IP, or a hostname when there is no IP.
                lb = svc.status.load_balancer.ingress if svc.status and svc.status.load_balancer else None
                addresses = [f"{a.ip or a.hostname}:{port.port}" for a in lb or [] if a.ip or a.hostname]
            result.append(
                {
                    "namespace": svc.metadata.namespace,
                    "via": svc.spec.type,
                    "addresses": addresses,
                    "service": svc.metadata.name,
                    "port": port.port,
                }
            )
    result.sort(key=lambda e: (e["namespace"], e["via"], e["service"] or ""))
    return result[:MAX_ITEMS]


@mcp.tool(annotations=READ_ONLY)
def argocd_apps(only_problems: bool = False) -> list[dict]:
    """Is Argo CD happy with my apps? Lists Argo CD Applications with their sync and health.

    sync: "Synced" = the cluster matches what is in Git. "OutOfSync" = it differs.
    health: "Healthy" = the app's pods and other parts are running fine.
    "Degraded", "Progressing" or "Missing" mean something is wrong or still starting.
    "Unknown" is shown when Argo CD has not reported yet (e.g. an app created seconds ago).
    A problem is anything that is not both Synced and Healthy. Problems are listed first.
    namespace: where the app is DEPLOYED (not where Argo CD keeps its Application object,
    which is always "argocd"). This tool only reads Argo CD's own namespace.
    revision: the Git commit (7 characters) or chart version Argo CD last compared the
    cluster with. If the app is OutOfSync, it may not be deployed yet.
    sources: the repository and path (or chart) the app is built from.
    last_sync: when the last sync finished.
    message: Argo CD's error, or the last sync's message if it did not succeed, else null.
    With only_problems false, an app that is not in this list is not managed by Argo CD.
    With only_problems true, a missing app may simply be healthy.
    only_problems: if true, leave out the apps that are Synced and Healthy.
    """
    try:
        items = custom.list_namespaced_custom_object(
            "argoproj.io", "v1alpha1", ARGOCD_NAMESPACE, "applications", _request_timeout=API_TIMEOUT
        )["items"]
    except API_ERRORS as e:
        # Name the resource that was denied, so the missing permission is clear.
        raise _api_error(e, "applications.argoproj.io")

    result = []
    for item in items:
        # Any part of status can be missing (or None) on an app created seconds ago,
        # so every step falls back to an empty dict with "or {}".
        status = item.get("status") or {}
        spec = item.get("spec") or {}
        sync = status.get("sync") or {}
        operation = status.get("operationState") or {}

        sync_status = sync.get("status") or "Unknown"
        health = (status.get("health") or {}).get("status") or "Unknown"
        problem = not (sync_status == "Synced" and health == "Healthy")
        if only_problems and not problem:
            continue

        # With several sources Argo CD fills the list "revisions" instead of "revision".
        revisions = sync.get("revisions") or ([sync["revision"]] if sync.get("revision") else [])
        revision = ", ".join(_short_revision(r) for r in revisions) or None

        # Only the repository, path and chart. Never anything else from a source:
        # Helm parameters and values can hold secrets.
        sources = []
        for source in spec.get("sources") or ([spec["source"]] if spec.get("source") else []):
            where = source.get("path") or source.get("chart")
            sources.append(_hide_logins(f"{source.get('repoURL')} {where}" if where else str(source.get("repoURL"))))

        # Argo CD's own errors first; otherwise the last sync's message if it didn't succeed.
        condition_messages = [
            c["message"] for c in status.get("conditions") or [] if c and c.get("message")
        ]
        if condition_messages:
            message = "; ".join(condition_messages)
        elif operation and operation.get("phase") != "Succeeded" and operation.get("message"):
            message = operation["message"]
        else:
            message = None
        if message:
            # Hide logins BEFORE cutting: a cut in the middle could leave half a login behind.
            message = _hide_logins(message)[:300]

        result.append(
            {
                "name": item["metadata"]["name"],
                # Where the app runs, not where its Application object lives.
                "namespace": (spec.get("destination") or {}).get("namespace"),
                "sync": sync_status,
                "health": health,
                "revision": revision,
                "sources": sources,
                "last_sync": operation.get("finishedAt"),
                "message": message,
                "_problem": problem,
            }
        )
    # Problems first, so the cap below can never hide one.
    result.sort(key=lambda a: (not a["_problem"], a["name"]))
    for a in result:
        del a["_problem"]
    return result[:MAX_ITEMS]


app.mount("/", mcp_app)  # Mount the MCP app at the root path (MCP endpoint: /mcp)
