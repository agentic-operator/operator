# The operator (Kopf controller): built from this directory and the shared parts
# operator/pyproject.toml declares, and nothing else of ours (docs/DESIGN.md#build-and-release).

# Each shared part this takes, as the bake file names it (docker-bake.hcl). Built without it,
# the part is this empty stage, and the build fails rather than fetch an image by that name.
FROM scratch AS common
FROM scratch AS kube
FROM scratch AS providers
# Our license, and what the image holds of others' (docs/DESIGN.md#license-and-notices).
FROM scratch AS notices
# The chart's decision policy, which the tests alone take: the data the decisions run on.
FROM scratch AS policy
# The OPA build the chart runs the policy with, for the tests' decisions.
FROM openpolicyagent/opa:1.23.3-static AS opa

FROM python:3.13-slim-bookworm AS runtime

# The exact release string, as tagged. pip normalises the version it records in package
# metadata (PEP 440 turns 0.3.0-dev into 0.3.0.dev0), so metadata alone cannot reproduce the
# tag the chart and the image are published under. Carry it verbatim instead.
ARG VERSION=0.0.0+unknown
ENV AGENTIC_OPERATOR_VERSION=$VERSION

# The app and its parts, from their build contexts, in one pip install: no source of ours stays
# in the image, and pip never looks a name of ours up on an index. Nothing else stays either:
# no pip cache (the build isolation's own pip does not see --no-cache-dir), no Markdown but the
# license notices packages must carry, and no pip: nothing here runs it, and scanners report the
# advisories of the libraries inside it (check 4).
RUN --mount=type=bind,from=common,source=pyproject.toml,target=/parts/common/pyproject.toml,rw \
    --mount=type=bind,from=common,source=src,target=/parts/common/src,rw \
    --mount=type=bind,from=kube,source=pyproject.toml,target=/parts/kube/pyproject.toml,rw \
    --mount=type=bind,from=kube,source=src,target=/parts/kube/src,rw \
    --mount=type=bind,from=providers,source=pyproject.toml,target=/parts/providers/pyproject.toml,rw \
    --mount=type=bind,from=providers,source=src,target=/parts/providers/src,rw \
    --mount=type=bind,source=pyproject.toml,target=/parts/operator/pyproject.toml,rw \
    --mount=type=bind,source=src,target=/parts/operator/src,rw \
    PIP_NO_CACHE_DIR=1 pip install --no-cache-dir /parts/common /parts/kube /parts/providers /parts/operator \
    && find /usr/local/lib/python3.13/site-packages -name '*.md' ! -path '*/licenses/*' \
         ! -iname '*LICEN[CS]E*' ! -iname 'COPY*' ! -iname '*NOTICE*' ! -iname 'AUTHORS*' -delete \
    && pip uninstall --yes pip

COPY --from=notices / /licenses/

RUN useradd -u 1000 -m runner
USER 1000:1000

# Watches AgentConversation resources and spawns role Jobs. --all-namespaces keeps it flexible;
# restrict with --namespace=<ns> at deploy time if preferred. Liveness on :8080/healthz.
CMD ["kopf", "run", "-m", "agentic_operator.operator.main", \
     "--all-namespaces", "--standalone", "--liveness=http://0.0.0.0:8080/healthz"]

# Its tests and mypy, in this image, which holds the app and its declared parts alone: an import
# of anything else fails here (docs/DESIGN.md#build-and-release, check 2).
FROM runtime AS test
USER root
COPY --from=opa /opa /usr/local/bin/opa
COPY --from=policy . /policy
ENV AGENTIC_POLICY_DIR=/policy
WORKDIR /app
COPY pyproject.toml ./
RUN python -m ensurepip --default-pip && pip install --no-cache-dir --group test
COPY src ./src
COPY tests ./tests
RUN pytest -q -p no:cacheprovider && mypy
