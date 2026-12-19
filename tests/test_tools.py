import pytest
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


def make_deployment(name, wanted, ready, updated, env=None, namespace="default"):
    """A fake Deployment. Pass None for ready/updated to mimic a status with no count."""
    return client.V1Deployment(
        metadata=client.V1ObjectMeta(name=name, namespace=namespace),
        spec=client.V1DeploymentSpec(
            replicas=wanted,
            selector=client.V1LabelSelector(),
            template=_template(f"example/{name}:1", env),
        ),
        status=client.V1DeploymentStatus(ready_replicas=ready, updated_replicas=updated),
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


def make_daemonset(name, wanted, ready, updated):
    return client.V1DaemonSet(
        metadata=client.V1ObjectMeta(name=name, namespace="default"),
        spec=client.V1DaemonSetSpec(selector=client.V1LabelSelector(), template=_template(f"example/{name}:1")),
        status=client.V1DaemonSetStatus(
            current_number_scheduled=wanted,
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
