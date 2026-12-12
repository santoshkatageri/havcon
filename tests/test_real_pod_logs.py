import json

from kubernetes.client.exceptions import ApiException

from src.providers.real import KubernetesClusterProvider


class _Core:
    def __init__(self, exc):
        self.exc = exc

    def read_namespaced_pod_log(self, **_):
        raise self.exc


def _provider(exc):
    p = KubernetesClusterProvider.__new__(KubernetesClusterProvider)
    p.core = _Core(exc)
    return p


def test_unstarted_container_returns_reason_not_exception():
    body = json.dumps({"message": 'container "x" is waiting to start: image can\'t be pulled'})
    exc = ApiException(status=400, reason="Bad Request")
    exc.body = body
    out = _provider(exc).get_pod_logs("ns", "pod")
    assert out.startswith("[no logs available:") and "image can't be pulled" in out


def test_non_json_error_body_falls_back_to_reason():
    exc = ApiException(status=400, reason="Bad Request")
    exc.body = "plain"
    assert "Bad Request" in _provider(exc).get_pod_logs("ns", "pod")
