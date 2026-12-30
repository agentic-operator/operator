"""Which build produced this, and is what I am looking at current?

Neither question was answerable from a cluster. `__version__` was a hardcoded "0.1.0" that
nothing ever updated -- v0.2.0-dev still said so -- and no status carried a generation, so a
spec the operator had not reconciled looked identical to one it had.
"""






import pytest

import agentic_operator.common.version


def test_the_exact_release_string_wins_over_normalised_metadata(monkeypatch):
    """pip records 0.3.0-dev as 0.3.0.dev0, so metadata cannot be matched against the tag.

    The image carries the tag verbatim, and that is what status.operatorVersion must report,
    or correlating a CR with a chart release means knowing PEP 440 normalisation rules.
    """
    import importlib

    from agentic_operator.common import version as pkg

    monkeypatch.setenv("AGENTIC_OPERATOR_VERSION", "0.3.0-dev")
    assert importlib.reload(pkg).__version__ == "0.3.0-dev"

    monkeypatch.delenv("AGENTIC_OPERATOR_VERSION")
    assert importlib.reload(pkg).__version__ != "0.3.0-dev"


def test_the_unknown_placeholder_never_masquerades_as_a_build(monkeypatch):
    """An image built without the build-arg inherits the Dockerfile default.

    That default must fall through to package metadata rather than being reported as if it
    were the version, or a mis-built image would claim to be `0.0.0+unknown` in every CR it
    touched -- which looks like a real build with a strange name.
    """
    import importlib

    from agentic_operator.common import version as pkg

    monkeypatch.setenv("AGENTIC_OPERATOR_VERSION", "0.0.0+unknown")
    assert importlib.reload(pkg).__version__ == _installed()


@pytest.mark.parametrize("blank", ["", "   "])
def test_an_empty_build_arg_falls_through_too(monkeypatch, blank):
    """An unset build-arg can arrive as an empty string rather than being absent."""
    import importlib

    from agentic_operator.common import version as pkg

    monkeypatch.setenv("AGENTIC_OPERATOR_VERSION", blank)
    assert importlib.reload(pkg).__version__ == _installed()


def _installed() -> str:
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as v

    try:
        return v("agentic-common")
    except PackageNotFoundError:
        return "0.0.0+unknown"


def test_the_version_is_readable_at_runtime():
    assert agentic_operator.common.version.__version__
