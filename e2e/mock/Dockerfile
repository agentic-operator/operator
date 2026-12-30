# The mocked GitLab and the mocked Claude API, for the end-to-end suite only. Tagged locally,
# never pushed, and no production image copies anything from e2e/ (tests/test_e2e_guard.py).
# E2E_APP picks the mock: e2e.mock.gitlab.app:from_env or e2e.mock.model:from_env.
FROM python:3.13-slim-bookworm

# git for the mocked GitLab's repositories and git http-backend.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY e2e/mock/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY e2e/__init__.py e2e/__init__.py
COPY e2e/mock e2e/mock

RUN useradd -u 1000 -m mock && mkdir -p /srv/gitlab && chown mock /srv/gitlab
USER 1000:1000
ENV E2E_APP=e2e.mock.gitlab.app:from_env E2E_ROOT=/srv/gitlab

EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn --factory \"$E2E_APP\" --host 0.0.0.0 --port 8080"]
