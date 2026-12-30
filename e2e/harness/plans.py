"""Scripts as the scenarios write them (``e2e.mock.scripts``): a planner's plan whose steps
carry their own scripts in their objectives, a step's report, a probe of what a pod reaches."""

from __future__ import annotations

from typing import Any

from e2e.mock.scripts import fenced


def step(role: str, objective: str, script: list[dict[str, Any]] | None = None,
         level: int = 1) -> dict[str, Any]:
    """A plan's step; its agent plays ``script``, which travels in the objective."""
    return {"role": role, "level": level,
            "objective": objective if script is None else f"{objective}\n\n{fenced(script)}"}


def plan(*steps: dict[str, Any], summary: str = "The plan.") -> dict[str, Any]:
    """A planner's result: a plan of ``steps``."""
    return {"result": {"summary": summary, "steps": list(steps)}}


def questions(summary: str) -> dict[str, Any]:
    """A planner's result with no steps: it asks."""
    return {"result": {"summary": summary, "steps": []}}


def done(summary: str = "Done.") -> dict[str, Any]:
    """A step's result: its part is done."""
    return {"result": {"outcome": "done", "summary": summary}}


def probe(*targets: tuple[str, str, int]) -> dict[str, Any]:
    """A bash action trying a TCP connection to each (name, host, port), printing
    ``PROBE <name> REACHED``, ``REFUSED`` -- a reset: nothing listens there, or a network
    policy rejects the packets, as kube-router does -- or ``BLOCKED``: no answer, as when a
    policy drops them. On a target that listens, REFUSED and BLOCKED both mean blocked."""
    tries = ", ".join(f"('{name}', '{host}', {port})" for name, host, port in targets)
    code = ("import socket\n"
            f"for name, host, port in [{tries}]:\n"
            "    s = socket.socket(); s.settimeout(5)\n"
            "    try:\n"
            "        s.connect((host, port)); print('PROBE', name, 'REACHED')\n"
            "    except ConnectionRefusedError:\n"
            "        print('PROBE', name, 'REFUSED')\n"
            "    except OSError:\n"
            "        print('PROBE', name, 'BLOCKED')\n")
    return {"bash": f"python3 -c \"{code}\""}


def gateway_probe(model: str) -> dict[str, Any]:
    """A bash action asking the model gateway, with the issue's own key from the agent's own
    environment, for what no key may have -- MCP servers, a code-execution tool, fast mode, US-only
    inference, a service tier, and any path but the Messages API: a file deleted, a session, a
    batch, /v1/messages/ -- and, as the control, web search, which every key may. Each body
    names the turn's model, which the gateway would otherwise pass on with the Anthropic key.
    Prints ``GATEWAY <name> <status>``."""
    code = (
        "import json, os, urllib.request, urllib.error\n"
        "base, key = os.environ['ANTHROPIC_BASE_URL'], os.environ['ANTHROPIC_AUTH_TOKEN']\n"
        f"m = {{'model': '{model}', 'max_tokens': 1, "
        "'messages': [{'role': 'user', 'content': 'hi'}]}\n"
        "p, named = '/v1/messages', {'model': m['model']}\n"
        "asks = {'mcp': (p, dict(m, mcp_servers=[{'type': 'url', 'url': 'https://x.example',"
        " 'name': 'x'}])),\n"
        "        'code': (p, dict(m, tools=[{'type': 'code_execution_20250825',"
        " 'name': 'code_execution'}])),\n"
        "        'fast': (p, dict(m, speed='fast')),\n"
        "        'geo': (p, dict(m, inference_geo='us')),\n"
        "        'tier': (p, dict(m, service_tier='auto')),\n"
        "        'files': ('/v1/files/file_e2e', named),\n"
        "        'sessions': ('/v1/sessions', dict(named, agent='x')),\n"
        "        'batches': ('/v1/messages/batches', dict(named, requests=[])),\n"
        "        'slash': ('/v1/messages/', m),\n"
        "        'search': (p, dict(m, tools=[{'type': 'web_search_20250305',"
        " 'name': 'web_search'}]))}\n"
        "for name, (path, body) in asks.items():\n"
        "    r = urllib.request.Request(base + path, json.dumps(body).encode(),\n"
        "        {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',\n"
        "         'anthropic-version': '2023-06-01'},\n"
        "        method='DELETE' if name == 'files' else 'POST')\n"
        "    try:\n"
        "        print('GATEWAY', name, urllib.request.urlopen(r, timeout=10).status)\n"
        "    except urllib.error.HTTPError as e:\n"
        "        print('GATEWAY', name, e.code)\n")
    return {"bash": f"python3 -c \"{code}\""}
