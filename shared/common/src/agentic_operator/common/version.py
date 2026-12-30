"""The version this build is, as published: one for every app and part of a release."""

import os
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _installed_version


def _resolve() -> str:
    """The version this build actually is, as published.

    Prefers the exact release string baked into the image, because pip normalises what it
    records in package metadata: PEP 440 rewrites ``0.3.0-dev`` as ``0.3.0.dev0``, so an
    operator reporting metadata alone cannot be string-matched against the chart version or
    the image tag it was published under. Falls back to metadata for a plain `pip install`,
    and to an obvious non-version for a source tree that was never installed at all.
    """
    exact = os.environ.get("AGENTIC_OPERATOR_VERSION", "").strip()
    if exact and exact != "0.0.0+unknown":
        return exact
    try:
        return _installed_version("agentic-common")
    except PackageNotFoundError:
        return "0.0.0+unknown"


__version__ = _resolve()
