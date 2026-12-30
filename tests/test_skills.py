"""A workspace's skills on the conversation's volume (docs/DESIGN.md#skills).

Real git throughout: every remote here is a local bare repository with tags, built by ``seed``.
What is under test is what a turn's agent gets -- which commit, which files -- and what the
volume does not do: fetch when nothing changed, keep an agent's edit, load a plugin's hooks.
"""


from __future__ import annotations

import pytest
from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.operator.skills import sources
from agentic_operator.runner.skills import (
    SkillUnavailable,
    Source,
    wanted,
)


def test_a_listed_skill_is_read_from_the_cluster(monkeypatch):
    asked = []

    def _get_cr(plural, namespace, name):
        asked.append((plural, namespace, name))
        return {"spec": {"repository": "https://github.com/obra/superpowers.git",
                         "version": "v7.0.2"}}

    monkeypatch.setattr(kube, "get_cr", _get_cr)

    listed = sources("ns", ["superpowers"])
    assert wanted(listed) == [
        Source("superpowers", "https://github.com/obra/superpowers.git", "v7.0.2")]
    assert asked == [("agentskills", "ns", "superpowers")]


def test_a_listed_skill_that_does_not_exist_is_missing(monkeypatch):
    def _get_cr(plural, namespace, name):
        raise ApiException(status=404, reason="Not Found")

    monkeypatch.setattr(kube, "get_cr", _get_cr)

    with pytest.raises(SkillUnavailable) as caught:
        wanted(sources("ns", ["superpowers"]))

    assert (caught.value.name, caught.value.why) == ("superpowers", "missing")


def test_a_skill_that_cannot_be_read_is_not_called_missing(monkeypatch):
    """Calling a refused read "missing" tells the admin to create an AgentSkill that exists;
    the fix is the operator's RBAC."""
    def _get_cr(plural, namespace, name):
        raise ApiException(status=403, reason="Forbidden")

    monkeypatch.setattr(kube, "get_cr", _get_cr)

    with pytest.raises(SkillUnavailable) as caught:
        wanted(sources("ns", ["superpowers"]))

    assert (caught.value.name, caught.value.why) == ("superpowers", "unreadable")
    assert "403" in caught.value.error
