"""Where a turn's pod finds the two Services it may call, the broker and the model gateway: at the
address and port Kubernetes set for each when the pod started, as the operator refers to them in
the Job's env (``jobs.broker_env``, ``jobs.gateway_env``). No DNS."""

from __future__ import annotations

import os


def base_url(what: str, host_name: str, port_name: str) -> str:
    """``what``'s address, from the variables that hold its host and its port.

    A reference the kubelet could not fill in is left as written: the Service did not exist then,
    and no request of this turn could reach it. Refused, before anything is spent."""
    host, port = os.environ.get(host_name, ""), os.environ.get(port_name, "")
    if not host or not port or "$(" in host or "$(" in port:
        raise RuntimeError(
            f"{host_name} and {port_name} do not name {what} ({host!r}, {port!r}): its Service "
            f"did not exist when this pod started"
        )
    if ":" in host:  # an IPv6 address
        host = f"[{host}]"
    return f"http://{host}:{port}"
