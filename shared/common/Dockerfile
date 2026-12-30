# The common part's tests and mypy, in an image holding it and the parts it declares alone: an
# import of anything else fails here (docs/DESIGN.md#build-and-release, check 2). The part ships
# inside the apps that take it; this image is never published.

FROM python:3.13-slim-bookworm AS test

# The part, from its build context: pip never looks a name of ours up on an index.
RUN --mount=type=bind,source=pyproject.toml,target=/parts/common/pyproject.toml,rw \
    --mount=type=bind,source=src,target=/parts/common/src,rw \
    pip install --no-cache-dir /parts/common

WORKDIR /app
COPY pyproject.toml ./
RUN pip install --no-cache-dir --group test
COPY src ./src
COPY tests ./tests
RUN pytest -q -p no:cacheprovider && mypy
