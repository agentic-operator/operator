"""One run of the pinned Claude Agent SDK and its bundled CLI, against the model at
``PROBE_MODEL_URL``, made by the runner's own functions: in a git repository, with a role's
tools, the runner's options and its structured output. Run in the runner image
(``python /probe.py``), it prints what the run ended with.

What it is for: to record what the CLI sends (``e2e/mock/recorded/``), and to prove the mocked
model against the CLI that ships, before any scenario relies on it. After an SDK upgrade, run it
again and compare.

Environment: ``PROBE_MODEL_URL`` (required), ``PROBE_PROMPT`` (the user prompt, carrying a
script), ``PROBE_BUDGET_USD`` (default 1.0), ``PROBE_MODEL`` (default claude-haiku-5-5), and
``ANTHROPIC_API_KEY``, which the CLI sends as ``x-api-key``, as the model gateway does.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile

from claude_agent_sdk import ClaudeAgentOptions

from agentic_operator.models.crd import AgentRoleSpec
from agentic_operator.runner import main as runner
from agentic_operator.runner.audit import Audit
from agentic_operator.runner.report import StepReport


async def main() -> None:
    repo = tempfile.mkdtemp(prefix="probe-")
    git = ["git", "-C", repo, "-c", "user.name=probe", "-c", "user.email=probe@example.com"]
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    model = os.environ.get("PROBE_MODEL", "claude-haiku-5-5")
    role = AgentRoleSpec(
        display_name="Engineer", discipline="engineering", system_prompt_template="",
        agent_options={
            "permission_mode": "dontAsk",
            "allowed_tools": ["Read", "Edit", "Write", "Glob", "Grep", "Bash", "WebFetch"],
            "max_budget_usd": float(os.environ.get("PROBE_BUDGET_USD", "1.0"))})
    options = runner._agent_kwargs(
        role, "You are an engineer.", model, repo, 8, False, forced=runner._forced_env(
            model=model, gateway=os.environ["PROBE_MODEL_URL"], broker="http://127.0.0.1:1",
            fetch_port="1", token="none", key="none"))
    written, result = await runner._run_agent(
        os.environ.get("PROBE_PROMPT", "Write a.txt."),
        ClaudeAgentOptions(**runner._ask_for(options, StepReport.model_json_schema())),
        Audit("none", {}))
    log = subprocess.run([*git, "log", "--format=%s"], capture_output=True, text=True)
    print(json.dumps({
        "result": None if result is None else {
            "subtype": result.subtype, "is_error": result.is_error,
            "total_cost_usd": result.total_cost_usd, "num_turns": result.num_turns,
            "structured_output": result.structured_output, "model_usage": result.model_usage},
        "texts": written, "files": sorted(os.listdir(repo)), "commits": log.stdout.splitlines(),
    }, default=str))


if __name__ == "__main__":
    asyncio.run(main())
