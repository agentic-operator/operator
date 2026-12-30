# The providers part's tests and mypy, in an image holding it and the parts it declares alone: an
# import of anything else fails here (docs/DESIGN.md#build-and-release, check 2). The part ships
# inside the apps that take it; this image is never published.

# Each shared part this takes, as the bake file names it (docker-bake.hcl). Built without it,
# the part is this empty stage, and the build fails rather than fetch an image by that name.
FROM scratch AS common

FROM python:3.13-slim-bookworm AS test

# The part and its parts, from their build contexts: pip never looks a name of ours up on an
# index.
RUN --mount=type=bind,from=common,source=pyproject.toml,target=/parts/common/pyproject.toml,rw \
    --mount=type=bind,from=common,source=src,target=/parts/common/src,rw \
    --mount=type=bind,source=pyproject.toml,target=/parts/providers/pyproject.toml,rw \
    --mount=type=bind,source=src,target=/parts/providers/src,rw \
    pip install --no-cache-dir /parts/common /parts/providers

WORKDIR /app
COPY pyproject.toml ./
RUN pip install --no-cache-dir --group test
COPY src ./src
COPY tests ./tests
RUN pytest -q -p no:cacheprovider && mypy
