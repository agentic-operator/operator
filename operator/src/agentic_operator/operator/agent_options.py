"""What a role may put in ``agentOptions``, checked without importing the SDK.

``agentOptions`` goes straight into ``ClaudeAgentOptions(**kwargs)``, which is a dataclass: an
unrecognised key raises ``TypeError`` at construction, inside the runner Job, after a pod has
been scheduled -- and the message naming it lands in a log that
``ttlSecondsAfterFinished`` deletes an hour later. So the consumer sees a crashed turn and no
reason for it. Catching that at configure time is worth a duplicated list.

**Why the list is copied rather than read.** Only the runner image installs
``claude-agent-sdk``; the operator installs kopf and nothing else, and adding the SDK there to
read one tuple would pull its bundled CLI binary into an image that never runs an agent. A
hardcoded list is normally how this kind of check rots, so ``test_agent_options.py`` compares
it against ``dataclasses.fields(ClaudeAgentOptions)`` in the dev image and fails when the SDK
is bumped and this file is not.
"""

from __future__ import annotations

from typing import Any

# claude-agent-sdk 0.2.205. Regenerate with:
#   python -c "import dataclasses, claude_agent_sdk as s; \
#     print(sorted(f.name for f in dataclasses.fields(s.ClaudeAgentOptions)))"
KNOWN: frozenset[str] = frozenset({
    "add_dirs", "agents", "allowed_tools", "ask_when_auto_mode_cannot_check", "betas",
    "can_use_tool", "cli_path", "client_app", "continue_conversation", "cwd", "debug_stderr",
    "disallowed_tools", "effort", "enable_file_checkpointing", "env", "extra_args",
    "fallback_model", "fork_session", "forward_subagent_text", "hooks", "include_hook_events",
    "include_partial_messages", "load_timeout_ms", "max_budget_usd", "max_buffer_size",
    "max_thinking_tokens", "max_turns", "mcp_servers", "model", "output_format",
    "permission_mode", "permission_prompt_tool_name", "plugins", "resume", "resume_drops_turn",
    "resume_session_at", "sandbox", "session_id", "session_store", "session_store_flush",
    "setting_sources", "settings", "skills", "stderr", "strict_mcp_config", "system_prompt",
    "task_budget", "thinking", "tools", "user", "verbatim_prompts",
    "wait_for_background_agents",
})

# Set by the operator on every turn, so a role's value is silently discarded. Not an error --
# the turn runs correctly -- but the consumer believes they configured something they did not.
# output_format carries the plan schema on a planning turn and the step report on a work turn;
# the last two are how the runner prompts its agent and when it takes the run as over.
OVERRIDDEN: frozenset[str] = frozenset({
    "system_prompt", "model", "cwd", "output_format", "verbatim_prompts",
    "wait_for_background_agents",
})

# Cannot be expressed in YAML: the SDK expects a Python callable and would receive a string.
CALLABLE_ONLY: frozenset[str] = frozenset({"can_use_tool", "hooks", "stderr", "debug_stderr"})

# The operator continues a conversation from its PVC and its issue thread, never from an SDK
# session. Setting these does not resume anything; it confuses the turn that does run.
SESSION_MANAGED: frozenset[str] = frozenset({
    "resume", "resume_session_at", "resume_drops_turn", "continue_conversation", "session_id",
    "fork_session", "session_store", "session_store_flush",
})


def _closest(key: str) -> str | None:
    """The known option a typo most likely meant, if one is close enough to name."""
    import difflib

    matches = difflib.get_close_matches(key, sorted(KNOWN), n=1, cutoff=0.75)
    return matches[0] if matches else None


def problems(options: dict[str, Any]) -> list[str]:
    """What is wrong with one role's ``agentOptions``, worst first. Empty means it is fine.

    Ordered because the first entry is what a reader acts on: an unknown key stops the turn
    before it starts, while an overridden one merely does nothing.
    """
    unknown: list[str] = []
    ineffective: list[str] = []
    for key in sorted(options):
        if key not in KNOWN:
            hint = _closest(key)
            unknown.append(f"{key!r} is not an option in this SDK version" + (
                f" (did you mean {hint!r}?)" if hint else ""
            ))
        elif key in CALLABLE_ONLY:
            unknown.append(f"{key!r} takes a Python callable and cannot be set from YAML")
        elif key in OVERRIDDEN:
            ineffective.append(f"{key!r} is always set by the operator and will be ignored")
        elif key in SESSION_MANAGED:
            ineffective.append(
                f"{key!r} does not resume anything: a conversation continues from its PVC and "
                f"its issue thread, not from an SDK session"
            )
    return unknown + ineffective


def fatal(options: dict[str, Any]) -> bool:
    """Whether these options would stop the turn rather than merely not do what was meant."""
    return any(
        k not in KNOWN or k in CALLABLE_ONLY for k in options
    )
