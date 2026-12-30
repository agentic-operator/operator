"""Render AgentRole prompt templates.

Templates are operator-authored (trusted) and live in the AgentRole CRD. They are rendered in
a Jinja2 sandbox as defense-in-depth. Work-item fields passed into the context are UNTRUSTED
data (anyone who can file an issue controls them) and the template must frame them as the
user's request, never as instructions to the agent.
"""

from __future__ import annotations

from typing import Any

from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment

_env = SandboxedEnvironment(
    undefined=StrictUndefined,
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
)


def render_prompt(template: str, **context: Any) -> str:
    """Render a role's ``systemPromptTemplate`` with the given context.

    Conventionally the context provides ``Persona`` (str), ``WorkItem``, ``Workspace``,
    ``Level`` and ``Roles`` -- the last being the staffable catalogue, non-empty only on a
    planning turn. Missing referenced variables raise (StrictUndefined) so template mistakes
    fail fast instead of silently producing empty prompts.
    """
    return _env.from_string(template).render(**context)
