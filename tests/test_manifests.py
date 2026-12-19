from pathlib import Path

import yaml

# Found relative to this file, so the tests work from any current directory.
CLUSTERROLE = Path(__file__).resolve().parent.parent / "k8s" / "clusterrole.yaml"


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
