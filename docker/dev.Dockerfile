# Image used only for linting, type-checking and the top-level tests, and as the driver of the
# end-to-end suite. Source is bind-mounted at runtime; this layer just provides the toolchain +
# deps.

# The decision policy is Rego, checked and tested with the same OPA build the chart runs.
FROM openpolicyagent/opa:1.23.3-static AS opa
# The chart is rendered in tests: what the policy's ConfigMap, check and sidecar look like.
FROM alpine/helm:3.22.0 AS helm

FROM python:3.13-slim-bookworm

COPY --from=opa /opa /usr/local/bin/opa
COPY --from=helm /usr/bin/helm /usr/local/bin/helm

# git is needed by the gitops round-trip tests.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /work

# Every app and shared part, editable, so ruff, mypy and the top-level tests resolve every
# import; the mount at /work then stands in for these copies.
COPY pyproject.toml ./
COPY shared/common/pyproject.toml shared/common/
COPY shared/common/src shared/common/src
COPY shared/kube/pyproject.toml shared/kube/
COPY shared/kube/src shared/kube/src
COPY shared/providers/pyproject.toml shared/providers/
COPY shared/providers/src shared/providers/src
COPY operator/pyproject.toml operator/
COPY operator/src operator/src
COPY receiver/pyproject.toml receiver/
COPY receiver/src receiver/src
COPY broker/pyproject.toml broker/
COPY broker/src broker/src
COPY runner-claude-agent/pyproject.toml runner-claude-agent/
COPY runner-claude-agent/src runner-claude-agent/src
RUN pip install --no-cache-dir --group dev \
      -e shared/common -e shared/kube -e shared/providers \
      -e operator -e receiver -e broker -e runner-claude-agent

CMD ["bash"]
