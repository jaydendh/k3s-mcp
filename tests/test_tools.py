import asyncio
from types import SimpleNamespace

import pytest
import urllib3
from kubernetes import client
from kubernetes.client.rest import ApiException
from mcp.server.mcpserver.exceptions import ToolError

from app import main


def make_node(conditions: dict[str, str], taints=None):
    """A fake node. conditions maps a condition type to its text status, e.g. {"Ready": "True"}."""
    return client.V1Node(
        metadata=client.V1ObjectMeta(name="node1", labels={}),
        spec=client.V1NodeSpec(taints=taints),
        status=client.V1NodeStatus(
            conditions=[client.V1NodeCondition(type=t, status=s) for t, s in conditions.items()],
            addresses=[client.V1NodeAddress(type="InternalIP", address="10.0.0.1")],
            node_info=client.V1NodeSystemInfo(
                kubelet_version="v1.36.2",
                architecture="amd64",
                boot_id="x",
                container_runtime_version="x",
                kernel_version="x",
                kube_proxy_version="x",
                machine_id="x",
                operating_system="linux",
                os_image="x",
                system_uuid="x",
            ),
        ),
    )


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


# --- list_workloads ---------------------------------------------------------
def _template(image: str, env=None):
    return client.V1PodTemplateSpec(
        spec=client.V1PodSpec(containers=[client.V1Container(name="c", image=image, env=env)])
    )


SAME = object()  # "total pods = the wanted number", the usual case


def make_deployment(name, wanted, ready, updated, env=None, namespace="default", total=SAME):
    """A fake Deployment. Pass None for ready/updated/total to mimic a status with no count.

    total is how many pods exist (status.replicas); it is more than wanted during a rollout.
    """
    if total is SAME:
        total = wanted
    return client.V1Deployment(
        metadata=client.V1ObjectMeta(name=name, namespace=namespace),
        spec=client.V1DeploymentSpec(
            replicas=wanted,
            selector=client.V1LabelSelector(),
            template=_template(f"example/{name}:1", env),
        ),
        status=client.V1DeploymentStatus(replicas=total, ready_replicas=ready, updated_replicas=updated),
    )


def make_statefulset(name, wanted, ready, updated):
    return client.V1StatefulSet(
        metadata=client.V1ObjectMeta(name=name, namespace="default"),
        spec=client.V1StatefulSetSpec(
            replicas=wanted,
            selector=client.V1LabelSelector(),
            service_name=name,
            template=_template(f"example/{name}:1"),
        ),
        status=client.V1StatefulSetStatus(
            replicas=wanted, ready_replicas=ready, updated_replicas=updated
        ),
    )


def make_daemonset(name, wanted, ready, updated, scheduled=SAME):
    """scheduled is how many pods exist (current_number_scheduled)."""
    if scheduled is SAME:
        scheduled = wanted
    return client.V1DaemonSet(
        metadata=client.V1ObjectMeta(name=name, namespace="default"),
        spec=client.V1DaemonSetSpec(selector=client.V1LabelSelector(), template=_template(f"example/{name}:1")),
        status=client.V1DaemonSetStatus(
            current_number_scheduled=scheduled,
            desired_number_scheduled=wanted,
            number_misscheduled=0,
            number_ready=ready,
            updated_number_scheduled=updated,
        ),
    )


def fake_apps(fake, deployments=(), statefulsets=(), daemonsets=()):
    """fake() replaces the whole apps object, so all three list calls go in together."""
    return fake(
        "apps",
        list_deployment_for_all_namespaces=list(deployments),
        list_stateful_set_for_all_namespaces=list(statefulsets),
        list_daemon_set_for_all_namespaces=list(daemonsets),
    )


def test_list_workloads_reports_each_kind(fake):
    # Wanted, ready and updated all differ, so reading the wrong field fails the test.
    fake_apps(
        fake,
        [make_deployment("web", 4, 3, 2)],
        [make_statefulset("db", 5, 4, 3)],
        [make_daemonset("agent", 3, 2, 1)],
    )
    result = {w["kind"]: w for w in main.list_workloads()}
    assert set(result) == {"Deployment", "StatefulSet", "DaemonSet"}
    assert (result["Deployment"]["ready"], result["Deployment"]["updated"]) == ("3/4", "2/4")
    assert (result["StatefulSet"]["ready"], result["StatefulSet"]["updated"]) == ("4/5", "3/5")
    assert (result["DaemonSet"]["ready"], result["DaemonSet"]["updated"]) == ("2/3", "1/3")
    assert result["Deployment"]["images"] == ["example/web:1"]


def test_list_workloads_treats_unset_replicas_as_one(fake):
    fake_apps(fake, [make_deployment("web", None, 1, 1)])
    workload = main.list_workloads()[0]
    assert (workload["ready"], workload["updated"]) == ("1/1", "1/1")


def test_list_workloads_only_problems(fake):
    fake_apps(
        fake,
        [
            make_deployment("healthy", 2, 2, 2),
            make_deployment("scaled-to-zero", 0, None, None),
            make_deployment("not-ready", 2, 1, 2),
            make_deployment("not-updated", 2, 2, 1),
        ],
    )
    names = {w["name"] for w in main.list_workloads(only_problems=True)}
    assert names == {"not-ready", "not-updated"}


def test_list_workloads_counts_a_missing_status_as_zero(fake):
    fake_apps(fake, [make_deployment("starting", 1, None, None)])
    workload = main.list_workloads()[0]
    assert (workload["ready"], workload["updated"]) == ("0/1", "0/1")


def test_list_workloads_puts_problems_first(fake):
    healthy = [make_deployment(f"a-{i:03}", 1, 1, 1) for i in range(200)]
    fake_apps(fake, healthy + [make_deployment("zzz", 1, 0, 0)])
    result = main.list_workloads()
    assert len(result) == 200
    assert result[0]["name"] == "zzz"


def test_list_workloads_filters_by_namespace(fake):
    calls = fake_apps(fake)
    main.list_workloads(namespace="headlamp")
    assert len(calls) == 3
    assert all(c["field_selector"] == "metadata.namespace=headlamp" for c in calls)


def test_list_workloads_never_returns_env_values(fake):
    env = [client.V1EnvVar(name="TOKEN", value="do-not-leak")]
    fake_apps(fake, [make_deployment("web", 1, 1, 1, env=env)])
    assert "do-not-leak" not in str(main.list_workloads())


def test_list_workloads_shows_a_stuck_one_copy_deployment(fake):
    # The new pod can't start, so Kubernetes keeps the old one: 1 ready and 1 updated, yet broken.
    stuck = make_deployment("stuck", 1, 1, 1, total=2)
    healthy = make_deployment("aaa-healthy", 1, 1, 1)
    fake_apps(fake, [healthy, stuck])
    everything = main.list_workloads()
    assert everything[0]["name"] == "stuck"  # problems first, even though "aaa" sorts before it
    assert (everything[0]["ready"], everything[0]["updated"], everything[0]["old_pods"]) == ("1/1", "1/1", 1)
    assert everything[1]["old_pods"] == 0
    assert [w["name"] for w in main.list_workloads(only_problems=True)] == ["stuck"]


def test_list_workloads_scaling_down_is_not_a_problem(fake):
    fake_apps(fake, [make_deployment("shrinking", 1, 3, 3, total=3)])
    workload = main.list_workloads(only_problems=True)
    assert workload == []


def test_list_workloads_old_pods_for_each_kind(fake):
    fake_apps(
        fake,
        [make_deployment("web", 3, 3, 1, total=4)],
        [make_statefulset("db", 5, 5, 3)],
        [make_daemonset("agent", 3, 3, 1)],
    )
    result = {w["kind"]: w["old_pods"] for w in main.list_workloads()}
    assert result == {"Deployment": 3, "StatefulSet": 2, "DaemonSet": 2}


def test_list_workloads_old_pods_is_zero_when_counts_are_missing(fake):
    # The client's DaemonSet model refuses None counts, so build this one by hand.
    # It looks like the real thing: Kubernetes leaves out a count that is zero.
    bare_daemonset = SimpleNamespace(
        metadata=SimpleNamespace(name="agent", namespace="default"),
        spec=SimpleNamespace(template=_template("example/agent:1")),
        status=SimpleNamespace(
            desired_number_scheduled=None,
            number_ready=None,
            updated_number_scheduled=None,
            current_number_scheduled=None,
        ),
    )
    fake_apps(fake, [make_deployment("web", 0, None, None, total=None)], [], [bare_daemonset])
    assert [w["old_pods"] for w in main.list_workloads()] == [0, 0]


@pytest.mark.parametrize(
    "denied, resource",
    [
        ("list_deployment_for_all_namespaces", "deployments"),
        ("list_stateful_set_for_all_namespaces", "statefulsets"),
        ("list_daemon_set_for_all_namespaces", "daemonsets"),
    ],
)
def test_list_workloads_explains_a_missing_permission(fake, denied, resource):
    responses = {
        "list_deployment_for_all_namespaces": [],
        "list_stateful_set_for_all_namespaces": [],
        "list_daemon_set_for_all_namespaces": [],
    }
    responses[denied] = ApiException(status=403)
    fake("apps", **responses)
    with pytest.raises(ToolError, match=f"Not allowed to read {resource}"):
        main.list_workloads()


# --- list_volumes -----------------------------------------------------------
def make_volume(name, claim=None, size="2Gi", node=None, reclaim="Delete", storage_class="local-path", phase="Bound"):
    """A fake PersistentVolume. claim is "namespace/name" or None; node is a hostname, a list of hostnames, or None."""
    claim_ref = None
    if claim:
        namespace, claim_name = claim.split("/")
        claim_ref = client.V1ObjectReference(namespace=namespace, name=claim_name)
    affinity = None
    nodes = [node] if isinstance(node, str) else node
    if nodes:
        term = client.V1NodeSelectorTerm(
            match_expressions=[
                client.V1NodeSelectorRequirement(key="kubernetes.io/hostname", operator="In", values=nodes)
            ]
        )
        affinity = client.V1VolumeNodeAffinity(required=client.V1NodeSelector(node_selector_terms=[term]))
    return client.V1PersistentVolume(
        metadata=client.V1ObjectMeta(name=name),
        spec=client.V1PersistentVolumeSpec(
            capacity={"storage": size},
            claim_ref=claim_ref,
            node_affinity=affinity,
            persistent_volume_reclaim_policy=reclaim,
            storage_class_name=storage_class,
        ),
        status=client.V1PersistentVolumeStatus(phase=phase),
    )


def make_claim(name, namespace="default", phase="Pending", size="1Gi", storage_class="local-path", volume=None):
    """A fake PersistentVolumeClaim. Pass size=None to leave out the resource requests."""
    requests = {"storage": size} if size else None
    return client.V1PersistentVolumeClaim(
        metadata=client.V1ObjectMeta(name=name, namespace=namespace),
        spec=client.V1PersistentVolumeClaimSpec(
            resources=client.V1VolumeResourceRequirements(requests=requests),
            storage_class_name=storage_class,
            volume_name=volume,
        ),
        status=client.V1PersistentVolumeClaimStatus(phase=phase),
    )


def fake_storage(fake, volumes=(), claims=()):
    """fake() replaces the whole v1 object, so both list calls go in together."""
    return fake(
        "v1",
        list_persistent_volume=list(volumes),
        list_persistent_volume_claim_for_all_namespaces=list(claims),
    )


def test_list_volumes_shows_owner_node_and_reclaim_policy(fake):
    fake_storage(fake, [make_volume("pvc-1", "uptime-kuma/uptime-kuma", node="jayden2")])
    assert main.list_volumes() == [
        {
            "claim": "uptime-kuma/uptime-kuma",
            "status": "Bound",
            "size": "2Gi",
            "node": "jayden2",
            "reclaim_policy": "Delete",
            "storage_class": "local-path",
            "volume": "pvc-1",
        }
    ]


def test_list_volumes_includes_a_waiting_claim(fake):
    fake_storage(
        fake,
        [make_volume("pvc-1", "a/data", node="jayden2")],
        [make_claim("waiting", "b", "Pending", size="5Gi")],
    )
    result = main.list_volumes()
    assert result[0]["claim"] == "b/waiting"
    assert result[0]["volume"] is None
    assert result[0]["status"] == "Pending"
    assert (result[0]["size"], result[0]["storage_class"]) == ("5Gi", "local-path")
    assert (result[0]["node"], result[0]["reclaim_policy"]) == (None, None)
    assert result[1]["volume"] == "pvc-1"


def test_list_volumes_lists_a_bound_claim_once(fake):
    fake_storage(
        fake,
        [make_volume("pvc-1", "a/data")],
        [make_claim("data", "a", "Bound", volume="pvc-1")],
    )
    assert len(main.list_volumes()) == 1


def test_list_volumes_handles_no_claim_and_no_node(fake):
    volume = make_volume("pvc-1", storage_class=None, phase="Available")
    fake_storage(fake, [volume])
    entry = main.list_volumes()[0]
    assert entry["claim"] is None
    assert entry["node"] is None
    assert entry["storage_class"] is None
    assert entry["status"] == "Available"


def test_list_volumes_handles_a_claim_without_requests(fake):
    fake_storage(fake, [], [make_claim("odd", size=None)])
    entry = main.list_volumes()[0]
    assert (entry["claim"], entry["size"]) == ("default/odd", None)


def test_list_volumes_orders_waiting_claims_then_claims_then_unclaimed(fake):
    fake_storage(
        fake,
        [make_volume("free"), make_volume("pvc-b", "a/b"), make_volume("pvc-a", "a/a")],
        [make_claim("w")],
    )
    assert [v["claim"] for v in main.list_volumes()] == ["default/w", "a/a", "a/b", None]


def test_list_volumes_caps_the_result(fake):
    fake_storage(fake, [make_volume(f"pv-{i}", f"a/c{i:03}") for i in range(250)], [make_claim("w")])
    result = main.list_volumes()
    assert len(result) == 200
    assert result[0]["claim"] == "default/w"


def test_list_volumes_filters_by_namespace(fake):
    calls = fake_storage(
        fake,
        [make_volume("pvc-a", "a/data"), make_volume("pvc-b", "b/data"), make_volume("free")],
        [make_claim("wait-a", "a"), make_claim("wait-b", "b")],
    )
    result = main.list_volumes(namespace="a")
    assert sorted(v["claim"] for v in result) == ["a/data", "a/wait-a"]
    # Only the claims call can be narrowed by the server; volumes are filtered in Python.
    assert any(c.get("field_selector") == "metadata.namespace=a" for c in calls)


@pytest.mark.parametrize(
    "denied, resource",
    [
        ("list_persistent_volume", "persistentvolumes"),
        ("list_persistent_volume_claim_for_all_namespaces", "persistentvolumeclaims"),
    ],
)
def test_list_volumes_explains_a_missing_permission(fake, denied, resource):
    responses = {"list_persistent_volume": [], "list_persistent_volume_claim_for_all_namespaces": []}
    responses[denied] = ApiException(status=403)
    fake("v1", **responses)
    with pytest.raises(ToolError, match=f"Not allowed to read {resource}"):
        main.list_volumes()


def test_list_volumes_includes_a_lost_claim(fake):
    fake_storage(fake, [], [make_claim("gone", phase="Lost", volume="pvc-9")])
    result = main.list_volumes()
    assert len(result) == 1
    assert (result[0]["status"], result[0]["volume"]) == ("Lost", None)


def test_list_volumes_shows_the_old_claim_of_a_released_volume(fake):
    fake_storage(fake, [make_volume("pvc-1", "a/old", reclaim="Retain", phase="Released")])
    entry = main.list_volumes()[0]
    assert (entry["claim"], entry["status"], entry["reclaim_policy"]) == ("a/old", "Released", "Retain")


def test_list_volumes_joins_several_nodes(fake):
    fake_storage(fake, [make_volume("pvc-1", "a/data", node=["jayden1", "jayden2"])])
    assert main.list_volumes()[0]["node"] == "jayden1, jayden2"


# --- list_exposed -----------------------------------------------------------
def make_ingress(name="headlamp", namespace="headlamp", rules=(), tls=None, default_service=None):
    """A fake Ingress. rules is a list of (host, [(path, service, port)]).

    host None = no host. service None = a backend that is not a Service.
    A port that is a string is a port name; a number is a port number.
    default_service is (service, port) for the Ingress's default backend.
    """
    ingress_rules = []
    for host, paths in rules:
        http_paths = []
        for path, service, port in paths:
            backend_service = None
            if service:
                port_obj = (
                    client.V1ServiceBackendPort(name=port)
                    if isinstance(port, str)
                    else client.V1ServiceBackendPort(number=port)
                )
                backend_service = client.V1IngressServiceBackend(name=service, port=port_obj)
            http_paths.append(
                client.V1HTTPIngressPath(
                    path=path, path_type="Prefix", backend=client.V1IngressBackend(service=backend_service)
                )
            )
        ingress_rules.append(client.V1IngressRule(host=host, http=client.V1HTTPIngressRuleValue(paths=http_paths)))
    default_backend = None
    if default_service:
        service, port = default_service
        default_backend = client.V1IngressBackend(
            service=client.V1IngressServiceBackend(name=service, port=client.V1ServiceBackendPort(number=port))
        )
    return client.V1Ingress(
        metadata=client.V1ObjectMeta(name=name, namespace=namespace),
        spec=client.V1IngressSpec(rules=ingress_rules, tls=tls, default_backend=default_backend),
    )


def make_service(name, namespace="default", type="ClusterIP", port=80, node_port=None, ips=(), hostname=None):
    """A fake Service with one port. ips / hostname fill in the LoadBalancer address."""
    ingress = [client.V1LoadBalancerIngress(ip=ip) for ip in ips]
    if hostname:
        ingress.append(client.V1LoadBalancerIngress(hostname=hostname))
    return client.V1Service(
        metadata=client.V1ObjectMeta(name=name, namespace=namespace),
        spec=client.V1ServiceSpec(type=type, ports=[client.V1ServicePort(port=port, node_port=node_port)]),
        status=client.V1ServiceStatus(load_balancer=client.V1LoadBalancerStatus(ingress=ingress or None)),
    )


def fake_exposed(fake, ingresses=(), services=()):
    """Ingresses come from `networking`, Services from `v1`: each needs its own fake."""
    ingress_calls = fake("networking", list_ingress_for_all_namespaces=list(ingresses))
    service_calls = fake("v1", list_service_for_all_namespaces=list(services))
    return ingress_calls, service_calls


def test_list_exposed_ingress(fake):
    fake_exposed(fake, [make_ingress(rules=[("headlamp.home.lan", [("/", "headlamp", 80)])])])
    assert main.list_exposed() == [
        {
            "namespace": "headlamp",
            "via": "Ingress",
            "addresses": ["http://headlamp.home.lan/"],
            "service": "headlamp",
            "port": 80,
        }
    ]


def test_list_exposed_uses_https_only_for_tls_hosts(fake):
    tls = [client.V1IngressTLS(hosts=["secure.home.lan"])]
    rules = [("secure.home.lan", [("/", "a", 80)]), ("plain.home.lan", [("/", "b", 80)])]
    fake_exposed(fake, [make_ingress(rules=rules, tls=tls)])
    addresses = {e["service"]: e["addresses"] for e in main.list_exposed()}
    assert addresses == {"a": ["https://secure.home.lan/"], "b": ["http://plain.home.lan/"]}


def test_list_exposed_tls_without_hosts_covers_every_host(fake):
    # Kubernetes treats a tls entry with no hosts list as covering all hosts of the Ingress.
    fake_exposed(fake, [make_ingress(rules=[("a.home.lan", [("/", "a", 80)])], tls=[client.V1IngressTLS()])])
    assert main.list_exposed()[0]["addresses"] == ["https://a.home.lan/"]


def test_list_exposed_named_port_and_no_host(fake):
    fake_exposed(fake, [make_ingress(rules=[(None, [("/", "web", "http")])])])
    entry = main.list_exposed()[0]
    assert entry["port"] == "http"
    assert entry["addresses"] == ["http://*/"]


def test_list_exposed_a_missing_path_counts_as_root(fake):
    fake_exposed(fake, [make_ingress(rules=[("a.home.lan", [(None, "a", 80)])])])
    assert main.list_exposed()[0]["addresses"] == ["http://a.home.lan/"]


def test_list_exposed_keeps_the_path(fake):
    fake_exposed(fake, [make_ingress(rules=[("a.home.lan", [("/api", "a", 80)])])])
    assert main.list_exposed()[0]["addresses"] == ["http://a.home.lan/api"]


def test_list_exposed_ingress_without_a_service(fake):
    fake_exposed(fake, [make_ingress(rules=[("a.home.lan", [("/", None, None)])])])
    entry = main.list_exposed()[0]
    assert entry["service"] is None
    assert entry["port"] is None


def test_list_exposed_skips_a_rule_without_http(fake):
    ingress = make_ingress()
    ingress.spec.rules = [client.V1IngressRule(host="a.home.lan")]
    fake_exposed(fake, [ingress])
    assert main.list_exposed() == []


def test_list_exposed_default_backend(fake):
    fake_exposed(fake, [make_ingress(default_service=("fallback", 8080))])
    entry = main.list_exposed()[0]
    assert (entry["addresses"], entry["service"], entry["port"]) == (["http://*/"], "fallback", 8080)


def test_list_exposed_default_backend_with_tls_for_all_hosts(fake):
    fake_exposed(fake, [make_ingress(default_service=("fallback", 80), tls=[client.V1IngressTLS()])])
    assert main.list_exposed()[0]["addresses"] == ["https://*/"]


def test_list_exposed_services(fake):
    fake_exposed(
        fake,
        services=[
            make_service("np", type="NodePort", port=8080, node_port=32537),
            make_service("lb", type="LoadBalancer", port=80, ips=["192.0.2.1", "192.0.2.2"]),
            make_service("lb-pending", type="LoadBalancer", port=80),
            make_service("lb-name", type="LoadBalancer", port=443, hostname="lb.example.com"),
            make_service("inside-only"),
        ],
    )
    result = {e["service"]: e for e in main.list_exposed()}
    assert set(result) == {"np", "lb", "lb-pending", "lb-name"}
    assert (result["np"]["via"], result["np"]["addresses"], result["np"]["port"]) == (
        "NodePort",
        ["any-node:32537"],
        8080,
    )
    assert result["lb"]["via"] == "LoadBalancer"
    assert result["lb"]["addresses"] == ["192.0.2.1:80", "192.0.2.2:80"]
    assert result["lb-pending"]["addresses"] == []
    assert result["lb-name"]["addresses"] == ["lb.example.com:443"]


def test_list_exposed_orders_by_namespace_then_via_then_service(fake):
    fake_exposed(
        fake,
        [make_ingress("i", "b", rules=[("a.home.lan", [("/", "z", 80)])])],
        [
            make_service("s", "b", type="NodePort", node_port=30000),
            make_service("t", "a", type="NodePort", node_port=30001),
        ],
    )
    assert [(e["namespace"], e["via"]) for e in main.list_exposed()] == [
        ("a", "NodePort"),
        ("b", "Ingress"),
        ("b", "NodePort"),
    ]


def test_list_exposed_lists_every_path_sorted_by_service(fake):
    # A path with no Service (service None) must sort next to normal ones without a crash.
    paths = [("/z", "z", 80), ("/a", "a", 80), ("/x", None, None)]
    fake_exposed(fake, [make_ingress(rules=[("h.home.lan", paths)])])
    result = main.list_exposed()
    assert [e["service"] for e in result] == [None, "a", "z"]
    assert [e["addresses"] for e in result] == [
        ["http://h.home.lan/x"],
        ["http://h.home.lan/a"],
        ["http://h.home.lan/z"],
    ]


def test_list_exposed_lists_every_service_port(fake):
    service = make_service("multi", type="NodePort", port=80, node_port=30080)
    service.spec.ports.append(client.V1ServicePort(port=443, node_port=30443))
    fake_exposed(fake, services=[service])
    result = main.list_exposed()
    assert sorted((e["port"], e["addresses"][0]) for e in result) == [
        (80, "any-node:30080"),
        (443, "any-node:30443"),
    ]


def test_list_exposed_caps_the_result(fake):
    services = [make_service(f"s{i:03}", type="NodePort", node_port=30000) for i in range(250)]
    fake_exposed(fake, services=services)
    assert len(main.list_exposed()) == 200


def test_list_exposed_filters_by_namespace(fake):
    ingress_calls, service_calls = fake_exposed(fake)
    main.list_exposed(namespace="headlamp")
    assert [c["field_selector"] for c in ingress_calls] == ["metadata.namespace=headlamp"]
    assert [c["field_selector"] for c in service_calls] == ["metadata.namespace=headlamp"]


def test_list_exposed_reads_all_namespaces_without_a_selector(fake):
    ingress_calls, service_calls = fake_exposed(fake)
    main.list_exposed()
    assert ingress_calls[0]["field_selector"] is None
    assert service_calls[0]["field_selector"] is None


@pytest.mark.parametrize(
    "denied, resource",
    [
        ("list_ingress_for_all_namespaces", "ingresses"),
        ("list_service_for_all_namespaces", "services"),
    ],
)
def test_list_exposed_explains_a_missing_permission(fake, denied, resource):
    ingress_response = ApiException(status=403) if denied == "list_ingress_for_all_namespaces" else []
    service_response = ApiException(status=403) if denied == "list_service_for_all_namespaces" else []
    fake("networking", list_ingress_for_all_namespaces=ingress_response)
    fake("v1", list_service_for_all_namespaces=service_response)
    with pytest.raises(ToolError, match=f"Not allowed to read {resource}"):
        main.list_exposed()


# --- argocd_apps ------------------------------------------------------------
FULL_ID = "7f5fbefa1b2c3d4e5f60718293a4b5c6d7e8f901"  # a 40-character commit ID
OTHER_ID = "0a1b2c3d4e5f60718293a4b5c6d7e8f9012a3b4c"


def make_app(
    name="headlamp",
    sync="Synced",
    health="Healthy",
    revision=FULL_ID,
    sources=None,
    deploy_ns="headlamp",
    **status_extra,
):
    """A fake Argo CD Application, as the plain dict the API returns.

    sources is a list of source dicts; the default is one source with a path.
    status_extra goes straight into status (conditions, operationState, ...).
    """
    if sources is None:
        sources = [{"repoURL": "https://github.com/example/Homelab.git", "path": "apps/headlamp"}]
    return {
        "metadata": {"name": name, "namespace": "argocd"},
        "spec": {"sources": sources, "destination": {"namespace": deploy_ns}},
        "status": {
            "sync": {"status": sync, "revision": revision},
            "health": {"status": health},
            "operationState": {"phase": "Succeeded", "finishedAt": "2026-12-01T10:00:00Z"},
            **status_extra,
        },
    }


class FakeCustom:
    """Stands in for main.custom. Records each call and returns {"items": [...]}."""

    def __init__(self, response):
        self.response = response
        self.calls = []

    def list_namespaced_custom_object(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if isinstance(self.response, Exception):
            raise self.response
        return {"items": self.response}


@pytest.fixture
def fake_custom(monkeypatch):
    def install(response):
        custom = FakeCustom(response)
        monkeypatch.setattr(main, "custom", custom, raising=False)
        return custom

    return install


def test_argocd_apps_healthy(fake_custom):
    fake_custom([make_app()])
    [app] = main.argocd_apps()
    assert app == {
        "name": "headlamp",
        "namespace": "headlamp",
        "sync": "Synced",
        "health": "Healthy",
        "revision": "7f5fbef",
        "sources": ["https://github.com/example/Homelab.git apps/headlamp"],
        "last_sync": "2026-12-01T10:00:00Z",
        "message": None,
    }


def test_argocd_apps_reads_the_exact_call(fake_custom):
    custom = fake_custom([])
    main.argocd_apps()
    assert custom.calls == [
        (("argoproj.io", "v1alpha1", "argocd", "applications"), {"_request_timeout": main.API_TIMEOUT})
    ]


def test_argocd_apps_only_problems(fake_custom):
    fake_custom(
        [
            make_app("ok"),
            make_app("drifted", sync="OutOfSync"),
            make_app("broken", health="Degraded"),
        ]
    )
    assert [a["name"] for a in main.argocd_apps(only_problems=True)] == ["broken", "drifted"]


def test_argocd_apps_puts_problems_first_then_sorts_by_name(fake_custom):
    fake_custom([make_app("b-ok"), make_app("z-bad", sync="OutOfSync"), make_app("a-ok"), make_app("m-bad", health="Missing")])
    assert [a["name"] for a in main.argocd_apps()] == ["m-bad", "z-bad", "a-ok", "b-ok"]


def test_argocd_apps_message_prefers_conditions(fake_custom):
    app = make_app(
        conditions=[{"type": "ComparisonError", "message": "first problem"}, {"type": "X", "message": "second problem"}],
        operationState={"phase": "Failed", "message": "sync failed"},
    )
    fake_custom([app])
    assert main.argocd_apps()[0]["message"] == "first problem; second problem"


def test_argocd_apps_message_falls_back_to_a_failed_operation(fake_custom):
    fake_custom([make_app(operationState={"phase": "Failed", "message": "sync failed"})])
    assert main.argocd_apps()[0]["message"] == "sync failed"


def test_argocd_apps_message_ignores_a_succeeded_operation(fake_custom):
    fake_custom([make_app(operationState={"phase": "Succeeded", "message": "successfully synced"})])
    assert main.argocd_apps()[0]["message"] is None


def test_argocd_apps_cuts_a_long_message_to_300(fake_custom):
    fake_custom([make_app(conditions=[{"message": "x" * 500}])])
    assert main.argocd_apps()[0]["message"] == "x" * 300


def test_argocd_apps_without_status(fake_custom):
    fake_custom([{"metadata": {"name": "new"}, "spec": {}}])
    [app] = main.argocd_apps()
    assert (app["sync"], app["health"]) == ("Unknown", "Unknown")
    assert (app["revision"], app["last_sync"], app["message"]) == (None, None, None)
    assert (app["namespace"], app["sources"]) == (None, [])


@pytest.mark.parametrize(
    "status",
    [
        None,
        {},
        {"sync": None, "health": None, "operationState": None, "conditions": None},
        {"sync": {}, "health": {}, "operationState": {}, "conditions": []},
    ],
)
def test_argocd_apps_survives_missing_or_none_status_parts(fake_custom, status):
    fake_custom([{"metadata": {"name": "new"}, "spec": {"destination": None, "sources": None}, "status": status}])
    app = main.argocd_apps()[0]
    assert (app["sync"], app["health"], app["revision"], app["last_sync"]) == ("Unknown", "Unknown", None, None)
    assert app["message"] is None


def test_argocd_apps_treats_an_app_without_status_as_a_problem(fake_custom):
    fake_custom([{"metadata": {"name": "new"}, "spec": {}}, make_app("ok")])
    assert [a["name"] for a in main.argocd_apps(only_problems=True)] == ["new"]


def test_argocd_apps_hides_logins(fake_custom):
    url = "https://bob:s3cret@example.com/r.git"
    fake_custom(
        [
            make_app(
                sources=[{"repoURL": url, "path": "p"}],
                conditions=[{"message": f"failed to fetch {url}: denied"}],
            )
        ]
    )
    result = main.argocd_apps()
    assert "s3cret" not in str(result)
    assert "bob" not in str(result)
    assert result[0]["sources"][0] == "https://example.com/r.git p"
    assert result[0]["message"] == "failed to fetch https://example.com/r.git: denied"


def test_argocd_apps_hides_a_login_that_crosses_the_300_mark(fake_custom):
    # Hiding comes first. Cutting first would leave "https://bob:s3" in the result.
    message = "x" * 290 + " https://bob:s3cret@example.com/r.git"
    fake_custom([make_app(conditions=[{"message": message}])])
    result = main.argocd_apps()[0]["message"]
    assert "bob" not in result and "s3" not in result
    assert result == ("x" * 290 + " https://example.com/r.git")[:300]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("https://bob:p@ss@example.com/r.git", "https://example.com/r.git"),
        ("https://ghp_madeuptoken@example.com/r.git", "https://example.com/r.git"),
        (
            "tried https://amy:one@a.example/x.git then https://cat:two@b.example/y.git",
            "tried https://a.example/x.git then https://b.example/y.git",
        ),
        ("git@github.com:a/b", "git@github.com:a/b"),
        ("https://example.com/r.git", "https://example.com/r.git"),
        ("see https://example.com/a@b and mail me@example.com", "see https://example.com/a@b and mail me@example.com"),
        ("ssh://git@example.com/r.git", "ssh://example.com/r.git"),
        ("", ""),
    ],
)
def test_hide_logins(text, expected):
    assert main._hide_logins(text) == expected


def test_hide_logins_leaves_nothing_of_a_password_with_an_at_sign():
    out = main._hide_logins("https://bob:p@ss@example.com/r.git")
    assert "bob" not in out and "ss@" not in out and "p@" not in out


HELM_ERROR = (
    "`helm template . --name-template x --set adminPassword=madeup-pw1 --set-string db=madeup-pw2` "
    "failed exit status 1: Error: chart not found"
)


@pytest.mark.parametrize(
    "text, gone",
    [
        ("https://bob:pw/with/slash@example.com/r.git", ["bob", "pw", "slash"]),
        ("https://bob:pw/s@sh@example.com/r.git", ["bob", "pw", "sh@"]),
        ("https:/bob:madeuppw@example.com/r.git", ["bob", "madeuppw"]),
        ("https://example.com/r.git?private_token=madeup1", ["madeup1"]),
        ("https://example.com/r?a=b&token=madeup2", ["madeup2"]),
        ("https://example.com/r?a=b&sig=madeup3&c=d", ["madeup3"]),
        ("https://example.com/r?pass=madeup10", ["madeup10"]),
        ("https://example.com/r?pwd=madeup11", ["madeup11"]),
        ("https://example.com/r?auth=madeup12", ["madeup12"]),
        ("https://example.com/r?jwt=madeup13", ["madeup13"]),
        ("`helm template . --set a=madeup4` failed", ["madeup4"]),
        ("`helm template . --set-string a=madeup5` failed", ["madeup5"]),
        ("`helm template . --set a=two words `and` madeup6` failed exit", ["madeup6", "words"]),
        ("`helm t --set a=madeup7` failed; `helm u --set b=madeup8` failed", ["madeup7", "madeup8"]),
        ("`helm template . --set a=madeup9 and no end", ["madeup9"]),
    ],
)
def test_hide_logins_removes_every_form(text, gone):
    out = main._hide_logins(text)
    for secret in gone:
        assert secret not in out


def test_hide_logins_keeps_the_useful_part_of_a_helm_error():
    assert main._hide_logins(HELM_ERROR) == "`helm ...` failed exit status 1: Error: chart not found"


@pytest.mark.parametrize(
    "text",
    [
        "https://example.com:8443/org/img@sha256:abc",
        "https://example.com/a@b",
        "git@github.com:a/b",
        "http://[::1]:8080/a@b",
        "https://h.com/r?ref=main&timeout=90s",
        "https://h.com/r?path=apps&depth=1",
        "Error: pass --set only once, see the docs",
    ],
)
def test_hide_logins_leaves_other_text_alone(text):
    assert main._hide_logins(text) == text


def test_hide_logins_cut_at_the_limit_leaves_nothing_of_a_login():
    text = "x" * (main.MAX_TEXT - 12) + " https://bob:madeuppw@example.com/r.git"
    out = main._hide_logins(text)
    assert len(out) <= main.MAX_TEXT
    assert "bob" not in out and "madeup" not in out and "https:" not in out


def test_hide_logins_is_fast_on_long_text():
    import time

    start = time.monotonic()
    for piece in ("://a:", "`helm ", "?token"):
        main._hide_logins(piece * 20000)  # 100,000+ characters each
    assert time.monotonic() - start < 2


def test_argocd_apps_hides_helm_parameters_in_a_message(fake_custom):
    fake_custom([make_app(conditions=[{"message": HELM_ERROR}])])
    result = main.argocd_apps()
    assert "madeup" not in str(result)
    assert result[0]["message"].startswith("`helm ...` failed exit status 1")


def test_argocd_apps_multiple_sources(fake_custom):
    fake_custom(
        [
            make_app(
                sources=[
                    {"repoURL": "https://example.com/app.git", "path": "deploy"},
                    {"repoURL": "https://charts.example.com", "chart": "grafana"},
                    {"repoURL": "https://example.com/values.git"},
                ],
                revision=None,
            )
        ]
    )
    assert main.argocd_apps()[0]["sources"] == [
        "https://example.com/app.git deploy",
        "https://charts.example.com grafana",
        "https://example.com/values.git",
    ]


def test_argocd_apps_a_path_wins_over_a_chart(fake_custom):
    fake_custom([make_app(sources=[{"repoURL": "https://example.com/r.git", "path": "p", "chart": "c"}])])
    assert main.argocd_apps()[0]["sources"] == ["https://example.com/r.git p"]


def test_argocd_apps_reads_a_single_source_field(fake_custom):
    app = make_app()
    del app["spec"]["sources"]
    app["spec"]["source"] = {"repoURL": "https://example.com/one.git", "path": "only"}
    fake_custom([app])
    assert main.argocd_apps()[0]["sources"] == ["https://example.com/one.git only"]


def test_argocd_apps_never_returns_helm_parameters_or_values(fake_custom):
    source = {
        "repoURL": "https://example.com/r.git",
        "path": "p",
        "helm": {
            "parameters": [{"name": "db.password", "value": "madeup-hunter2"}],
            "values": "token: madeup-tok3n",
        },
    }
    fake_custom([make_app(sources=[source])])
    result = main.argocd_apps()
    assert "madeup" not in str(result)
    assert "hunter2" not in str(result)


def test_argocd_apps_shortens_only_a_full_commit_id(fake_custom):
    fake_custom([make_app("git", revision=FULL_ID), make_app("chart", revision="45.10.12"), make_app("branch", revision="main")])
    revisions = {a["name"]: a["revision"] for a in main.argocd_apps()}
    assert revisions == {"git": "7f5fbef", "chart": "45.10.12", "branch": "main"}


def test_argocd_apps_joins_the_revisions_of_several_sources(fake_custom):
    app = make_app(revision="ignored-single")
    app["status"]["sync"]["revisions"] = [OTHER_ID, "45.10.12"]
    fake_custom([app])
    assert main.argocd_apps()[0]["revision"] == "0a1b2c3, 45.10.12"


def test_argocd_apps_namespace_is_where_the_app_is_deployed(fake_custom):
    fake_custom([make_app(deploy_ns="somewhere-else")])
    assert main.argocd_apps()[0]["namespace"] == "somewhere-else"


def test_argocd_apps_last_sync_is_the_finish_time(fake_custom):
    app = make_app(operationState={"phase": "Succeeded", "startedAt": "2026-12-01T09:59:00Z", "finishedAt": "2026-12-02T11:30:00Z"})
    fake_custom([app])
    assert main.argocd_apps()[0]["last_sync"] == "2026-12-02T11:30:00Z"


def test_argocd_apps_caps_the_result(fake_custom):
    # The problem is last in the input and last by name: cutting before sorting would lose it.
    fake_custom([make_app(f"app{i:03}") for i in range(250)] + [make_app("zzz-broken", health="Degraded")])
    result = main.argocd_apps()
    assert len(result) == 200
    assert result[0]["name"] == "zzz-broken"


def test_argocd_apps_explains_a_missing_permission(fake_custom):
    fake_custom(ApiException(status=403))
    with pytest.raises(ToolError, match=r"Not allowed to read applications\.argoproj\.io"):
        main.argocd_apps()


# --- the Kubernetes API can't be reached --------------------------------------
class AlwaysFails:
    """Stands in for a Kubernetes API object: every call raises the given error."""

    def __init__(self, error):
        self.error = error

    def __getattr__(self, name):
        def call(*args, **kwargs):
            raise self.error

        return call


SECRET_ADDRESS = "10.9.8.7"

# One entry per tool: the API object it uses (in main) and how to call it.
EVERY_TOOL = [
    ("v1", main.list_nodes, {}),
    ("v1", main.list_pods, {}),
    ("v1", main.get_pod_logs, {"namespace": "a", "pod": "b"}),
    ("v1", main.recent_events, {}),
    ("apps", main.list_workloads, {}),
    ("v1", main.list_volumes, {}),
    ("networking", main.list_exposed, {}),
    ("custom", main.argocd_apps, {}),
]


def _connection_errors():
    return [
        urllib3.exceptions.MaxRetryError(None, f"https://{SECRET_ADDRESS}:6443/api/v1/nodes"),
        urllib3.exceptions.ReadTimeoutError(None, f"https://{SECRET_ADDRESS}:6443/api/v1/nodes", "timed out"),
    ]


@pytest.mark.parametrize("api_name, tool, args", EVERY_TOOL, ids=[t[1].__name__ for t in EVERY_TOOL])
@pytest.mark.parametrize("error", _connection_errors(), ids=["refused", "timeout"])
def test_every_tool_explains_an_unreachable_api(monkeypatch, api_name, tool, args, error):
    monkeypatch.setattr(main, api_name, AlwaysFails(error))
    with pytest.raises(ToolError) as caught:
        tool(**args)
    message = str(caught.value)
    assert "Kubernetes API could not be reached" in message
    assert "control plane" in message
    assert SECRET_ADDRESS not in message


def test_the_403_and_404_messages_are_unchanged(monkeypatch):
    monkeypatch.setattr(main, "v1", AlwaysFails(ApiException(status=403)))
    with pytest.raises(ToolError) as caught:
        main.list_nodes()
    assert str(caught.value) == "Not allowed to read nodes (RBAC: missing get/list permission)."
    monkeypatch.setattr(main, "v1", AlwaysFails(ApiException(status=404)))
    with pytest.raises(ToolError) as caught:
        main.get_pod_logs("a", "b")
    assert str(caught.value) == "pod 'a/b' not found."


def test_get_pod_logs_still_explains_a_400(monkeypatch):
    monkeypatch.setattr(main, "v1", AlwaysFails(ApiException(status=400, reason="Bad Request")))
    with pytest.raises(ToolError, match="Could not read logs"):
        main.get_pod_logs("a", "b")


def test_every_tool_is_registered_read_only():
    # list_tools() returns a plain list of tools. A tool that loses annotations=READ_ONLY
    # (or a forgotten new tool) must fail here, not be noticed in the cluster.
    tools = asyncio.run(main.mcp.list_tools())
    assert {t.name for t in tools} == {
        "list_nodes",
        "list_pods",
        "get_pod_logs",
        "recent_events",
        "list_workloads",
        "list_volumes",
        "list_exposed",
        "argocd_apps",
    }
    for tool in tools:
        assert tool.annotations is not None, tool.name
        assert tool.annotations.read_only_hint is True, tool.name
