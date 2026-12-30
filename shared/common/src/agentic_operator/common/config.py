"""Process configuration loaded from the environment.

These are operator/runtime knobs (where the controller runs, the runtime a workspace that
names none gets, the cluster's default StorageClass), distinct from the per-workspace policy
expressed in the AgentWorkspace CRD.
"""

from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel


class Settings(BaseModel):
    """Runtime settings for the operator, receiver and runner processes."""

    namespace: str = "agentic-system"
    # The AgentRuntime a workspace that names none runs in: the one the chart installs
    # (README.md#runtimes). The chart sets DEFAULT_RUNTIME to the name it gives it.
    default_runtime: str = "claude-agent"
    # Fallback StorageClass for conversation PVCs when a workspace does not set one.
    default_storage_class: str = ""
    log_level: str = "INFO"
    # The chart's workflow.advance: the policy every workspace runs under unless it overrides
    # it (workflow.policy). Empty means the default. Validated here, so a typo stops the
    # operator at startup instead of quietly running every workspace on the default.
    workflow_advance: Literal["", "onComment", "automatic"] = ""
    # The OPA that holds the decision policy: the sidecar in the operator's own pod, reachable
    # on localhost only (docs/DESIGN.md#threat-model).
    opa_url: str = "http://127.0.0.1:8181"
    # The broker's Service, in the namespace the runners run in: each turn's pod finds it by
    # the variables Kubernetes sets for it (common/jobs.py, broker_env). The chart sets it;
    # without it no turn could reach the broker, so the operator does not start.
    broker_service: str = ""
    # The broker's: this release's runner image, which a runner of another release is told to be
    # rebuilt FROM (README.md#runtimes). The chart sets it.
    runner_base_image: str = ""
    # The model gateway's Service, which each turn's pod finds by the variables Kubernetes sets
    # for it, and the Secret the operator writes its configuration to
    # (docs/DESIGN.md#the-model-gateway). The chart sets both; without them the operator does
    # not start.
    gateway_service: str = ""
    gateway_config_secret: str = ""
    # Where the gateway sends Anthropic's calls: Anthropic's API when empty, else a base URL
    # Anthropic's paths go after -- the end-to-end suite's stand-in (gateway.anthropicBaseUrl).
    gateway_upstream: str = ""
    # The broker's: the hosts a turn's web fetch may reach, comma-separated -- exact names, or *.
    # for subdomains (broker.fetchHosts; broker/fetch.py). Empty refuses every host.
    fetch_hosts: str = ""

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            namespace=os.getenv("POD_NAMESPACE")
            or os.getenv("OPERATOR_NAMESPACE")
            or "agentic-system",
            default_runtime=os.getenv("DEFAULT_RUNTIME", "claude-agent"),
            default_storage_class=os.getenv("DEFAULT_STORAGE_CLASS", ""),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            workflow_advance=os.getenv("WORKFLOW_ADVANCE", ""),  # type: ignore[arg-type]
            opa_url=os.getenv("OPA_URL", "http://127.0.0.1:8181"),
            broker_service=os.getenv("BROKER_SERVICE", ""),
            runner_base_image=os.getenv("RUNNER_BASE_IMAGE", ""),
            gateway_service=os.getenv("GATEWAY_SERVICE", ""),
            gateway_config_secret=os.getenv("GATEWAY_CONFIG_SECRET", ""),
            gateway_upstream=os.getenv("GATEWAY_UPSTREAM", ""),
            fetch_hosts=os.getenv("FETCH_HOSTS", ""),
        )
