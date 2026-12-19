from kubernetes import client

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
