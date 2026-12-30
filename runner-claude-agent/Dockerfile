# The runner for the Claude Agent SDK, named for the agent it drives (runner-claude-agent): one
# turn of one agent. Python, git and the SDK, which ships a self-contained `claude` CLI at
# claude_agent_sdk/_bundled/claude, so no separate Node.js / npm / claude-code install. Built from
# this directory and common, the one shared part it takes: no tracker driver, no API server client
# (docs/DESIGN.md#build-and-release).

# Each shared part this takes, as the bake file names it (docker-bake.hcl). Built without it,
# the part is this empty stage, and the build fails rather than fetch an image by that name.
FROM scratch AS common
# Our license, and what the image holds of others' (docs/DESIGN.md#license-and-notices).
FROM scratch AS notices

FROM python:3.13-slim-bookworm AS runtime

# git for repo operations; libstdc++6 is the runtime lib the bundled CLI needs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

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
    --mount=type=bind,source=pyproject.toml,target=/parts/runner/pyproject.toml,rw \
    --mount=type=bind,source=src,target=/parts/runner/src,rw \
    PIP_NO_CACHE_DIR=1 pip install --no-cache-dir /parts/common /parts/runner \
    && find /usr/local/lib/python3.13/site-packages -name '*.md' ! -path '*/licenses/*' \
         ! -iname '*LICEN[CS]E*' ! -iname 'COPY*' ! -iname '*NOTICE*' ! -iname 'AUTHORS*' -delete \
    && pip uninstall --yes pip

# Claude Code's managed settings, which no role and no project file can change: WebFetch
# first asks api.anthropic.com whether a host may be fetched, directly and not through the
# model gateway, which the pod cannot reach. The broker's fetch proxy decides instead, by the
# chart's broker.fetchHosts (docs/DESIGN.md#the-broker).
COPY managed-settings.json /etc/claude-code/managed-settings.json

COPY --from=notices / /licenses/

RUN useradd -u 1000 -m -d /home/runner runner
ENV HOME=/home/runner
USER 1000:1000

CMD ["agentic-runner"]

# Its tests and mypy, in this image, which holds the app and its declared parts alone: an import
# of anything else fails here (docs/DESIGN.md#build-and-release, check 2).
FROM runtime AS test
USER root
WORKDIR /app
COPY pyproject.toml ./
RUN python -m ensurepip --default-pip && pip install --no-cache-dir --group test
COPY src ./src
COPY tests ./tests
RUN pytest -q -p no:cacheprovider && mypy
