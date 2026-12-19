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
