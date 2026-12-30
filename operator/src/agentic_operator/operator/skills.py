"""The AgentSkills a workspace lists, read from the cluster for a turn's input
(docs/DESIGN.md#skills). The operator reads them; the runner installs them (``runner.skills``),
holding no client for the API server.
"""

from __future__ import annotations

from collections.abc import Sequence

from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.models.crd import AgentSkillSpec
from agentic_operator.models.turn import SkillSource


def sources(namespace: str, names: Sequence[str]) -> list[SkillSource]:
    """The AgentSkills ``names`` refers to, read from the cluster now, in that order -- the
    operator's, for a turn's input. One that cannot be read says why, for the runner to report
    (``wanted``): a turn whose skills cannot all be installed does not run."""
    found = []
    for name in names:
        try:
            obj = kube.get_cr(kube.SKILLS, namespace, name)
        except ApiException as exc:
            if exc.status == 404:
                found.append(SkillSource(name=name, unavailable="missing"))
            else:
                found.append(SkillSource(name=name, unavailable="unreadable",
                                         error=f"{exc.status} {exc.reason}"))
            continue
        spec = AgentSkillSpec.model_validate(obj["spec"])
        found.append(SkillSource(name=name, repository=spec.repository, version=spec.version))
    return found
