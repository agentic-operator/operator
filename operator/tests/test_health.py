"""Readiness reflects Kubernetes-API access: 2xx -> ready, 403/unreachable -> not ready."""

from kubernetes.client.exceptions import ApiException

from agentic_operator.operator import health


class _OkExt:
    def list_custom_resource_definition(self, **_):
        return object()


class _ForbiddenExt:
    def list_custom_resource_definition(self, **_):
        raise ApiException(status=403, reason="Forbidden")


class _UnreachableExt:
    def list_custom_resource_definition(self, **_):
        raise OSError("connection refused")


class _OkCustomObjects:
    def list_cluster_custom_object(self, *_a, **_k):
        return {"items": []}


def _reset_cache():
    health._cache = None


def test_ready_when_k8s_api_ok(monkeypatch):
    _reset_cache()
    monkeypatch.setattr(health.client, "ApiextensionsV1Api", _OkExt)
    monkeypatch.setattr(health.kube, "custom_objects", lambda: _OkCustomObjects())
    ready, _ = health.readiness()
    assert ready is True


def test_not_ready_on_crd_403(monkeypatch):
    _reset_cache()
    monkeypatch.setattr(health.client, "ApiextensionsV1Api", _ForbiddenExt)
    ready, detail = health.readiness()
    assert ready is False
    assert "403" in detail


def test_not_ready_when_api_unreachable(monkeypatch):
    _reset_cache()
    monkeypatch.setattr(health.client, "ApiextensionsV1Api", _UnreachableExt)
    ready, detail = health.readiness()
    assert ready is False
    assert "customresourcedefinitions" in detail


def test_the_operator_drops_aiohttp_probe_lines():
    """kopf serves its liveness endpoint through aiohttp, which logs every kubelet probe.

    At a 20s period those lines were all of an idle operator's log, so a real event sat
    thousands of lines back. The receiver's uvicorn fix did not cover this.
    """
    import logging

    from agentic_operator.common.logging import quieten_access_logs

    quieten_access_logs("aiohttp.access", frozenset({"/healthz", "/readyz"}))
    access = logging.getLogger("aiohttp.access")
    assert access.filters, "no filter installed, so every probe is logged"

    def line(path):
        # aiohttp bakes the request into the message, unlike uvicorn which passes args.
        return logging.LogRecord(
            "aiohttp.access", logging.INFO, "", 0,
            f'1.2.3.4 [17/Aug/2026:12:00:00 +0000] "GET {path} HTTP/1.1" 200 179 "-" "kube-probe"',
            None, None,
        )

    assert not all(f.filter(line("/healthz")) for f in access.filters)
    assert not all(f.filter(line("/readyz")) for f in access.filters)
    assert all(f.filter(line("/metrics")) for f in access.filters), (
        "only the probe paths are noise; anything else must still be logged"
    )


def test_the_operator_startup_installs_the_filter(monkeypatch):
    """The helper only helps if startup calls it."""
    import logging

    from agentic_operator.operator import main as op

    access = logging.getLogger("aiohttp.access")
    access.filters[:] = []
    monkeypatch.setattr(op.kube, "load_config", lambda: None)
    monkeypatch.setattr(op.health, "serve_readiness", lambda: None)
    monkeypatch.setattr(op, "check_crd", lambda: None)
    monkeypatch.setattr(op.settings, "broker_service", "agentic-operator-broker")
    monkeypatch.setattr(op.settings, "gateway_service", "agentic-operator-gateway")
    monkeypatch.setattr(op.settings, "gateway_config_secret", "agentic-operator-gateway-config")
    monkeypatch.setattr(op.gateway, "sync", lambda namespace: True)
    monkeypatch.setattr(op, "load_policy", lambda url: None)

    op.startup()
    assert access.filters, "startup did not quieten the probe access log"


def test_the_operator_startup_holds_the_policy_it_checked(monkeypatch):
    """Every decision asks ENGINE. Startup is the only thing that sets it, from the URL the
    chart gives; without it every wake fails closed and nothing ever happens."""
    from agentic_operator.operator import main as op

    held = object()
    asked: list[str] = []
    monkeypatch.setattr(op.kube, "load_config", lambda: None)
    monkeypatch.setattr(op.health, "serve_readiness", lambda: None)
    monkeypatch.setattr(op, "check_crd", lambda: None)
    monkeypatch.setattr(op, "load_policy", lambda url: asked.append(url) or held)
    monkeypatch.setattr(op, "ENGINE", None)
    monkeypatch.setattr(op.settings, "opa_url", "http://127.0.0.1:8181")
    monkeypatch.setattr(op.settings, "broker_service", "agentic-operator-broker")
    monkeypatch.setattr(op.settings, "gateway_service", "agentic-operator-gateway")
    monkeypatch.setattr(op.settings, "gateway_config_secret", "agentic-operator-gateway-config")
    monkeypatch.setattr(op.gateway, "sync", lambda namespace: True)

    op.startup()
    assert op.ENGINE is held and asked == ["http://127.0.0.1:8181"]


def test_the_operator_does_not_start_without_the_brokers_service(monkeypatch):
    """Every turn's pod finds the broker by the variables Kubernetes sets for its Service; with
    no Service named, each turn would start and fail on its first call. Through the startup
    handler, which is what runs the check."""
    import kopf
    import pytest

    from agentic_operator.operator import main as op

    monkeypatch.setattr(op.kube, "load_config", lambda: None)
    monkeypatch.setattr(op.health, "serve_readiness", lambda: None)
    monkeypatch.setattr(op, "check_crd", lambda: None)
    monkeypatch.setattr(op, "load_policy", lambda url: None)
    monkeypatch.setattr(op.settings, "broker_service", "")
    with pytest.raises(kopf.PermanentError, match="BROKER_SERVICE"):
        op.startup()


def test_a_probe_that_hangs_up_does_not_print_a_traceback(monkeypatch):
    """kube-probe closes as soon as it has the status line, every 20 seconds, forever.

    Left unhandled that is a multi-line Python traceback in an otherwise structured JSON log
    stream, often enough to bury real errors.
    """
    from agentic_operator.operator import health

    monkeypatch.setattr(health, "readiness", lambda: (True, "ok"))

    class _HungUp:
        def write(self, _data):
            raise BrokenPipeError(32, "Broken pipe")

    handler = health._Handler.__new__(health._Handler)
    handler.path = "/readyz"
    handler.wfile = _HungUp()
    handler.send_response = lambda *a, **k: None
    handler.send_header = lambda *a, **k: None
    handler.end_headers = lambda: None

    handler.do_GET()  # must not raise
