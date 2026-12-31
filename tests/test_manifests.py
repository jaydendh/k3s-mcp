from pathlib import Path

import yaml

from app import main

# Found relative to this file, so the tests work from any current directory.
K8S = Path(__file__).resolve().parent.parent / "k8s"
CLUSTERROLE = K8S / "clusterrole.yaml"


def rbac() -> set[tuple[str, str, str]]:
    """The ClusterRole as a set of (api_group, resource, verb)."""
    role = yaml.safe_load(CLUSTERROLE.read_text(encoding="utf-8"))
    return {
        (group, resource, verb)
        for rule in role["rules"]
        for group in rule["apiGroups"]
        for resource in rule["resources"]
        for verb in rule["verbs"]
    }


def test_clusterrole_grants_exactly_what_the_tools_use():
    assert rbac() == {
        ("", "nodes", "list"),
        ("", "pods", "list"),
        ("", "events", "list"),
        ("", "pods/log", "get"),
        ("apps", "deployments", "list"),
        ("apps", "statefulsets", "list"),
        ("apps", "daemonsets", "list"),
        ("", "persistentvolumes", "list"),
        ("", "persistentvolumeclaims", "list"),
        ("", "services", "list"),
        ("networking.k8s.io", "ingresses", "list"),
        ("argoproj.io", "applications", "list"),
    }


def test_server_answers_to_every_ingress_name():
    # A name that is only in the Ingress gets 421 Misdirected Request.
    ingress = yaml.safe_load((K8S / "ingress.yaml").read_text(encoding="utf-8"))
    hosts = {rule["host"] for rule in ingress["spec"]["rules"]}
    assert "mcp.lab.crimsonbadger.org" in hosts
    assert hosts <= set(main.SECURITY.allowed_hosts)
