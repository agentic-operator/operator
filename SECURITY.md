# Security

## Report a hole

Privately, through GitHub: on [the repository's page](https://github.com/agentic-operator/operator),
open **Security and quality**, then **Report a vulnerability**. Please open no issue or pull request
about it, and write about it nowhere else, until a fix is released.

Say, with secrets and anything private taken out:

- which release you run, and what matters of your setup: the chart's values, the workspace, the roles;
- what somebody can do, and who they have to be to do it: a stranger, a `member`, an agent, another
  pod in the cluster;
- how to see it happen.

One person maintains the operator and answers reports as time allows, so no deadline is promised. The
answer, and the fix as it takes shape, are in the report itself. When the fix is out, the advisory is
published and credits you, unless you would rather it did not.

## What gets fixed

The latest release alone. A fix is a new release, and
[docs/UPGRADING.md](docs/UPGRADING.md) says what it changes for you.

## What is a hole

The README's [Security](README.md#security) says who is trusted, what an agent can reach and what each
part holds. A hole is anything that breaks what it says. For example:

- someone the workspace grades `none` is heard, or someone who is not an `approver` signs a plan;
- an agent, or a text it reads, gets at a key, at another issue's branch or conversation, or at an
  address it should not reach;
- someone who cannot sign a webhook gets the receiver to act;
- what an agent writes runs as a command on the tracker or the code host.

These are not:

- **What an admin can do.** Whoever may write the release namespace, an AgentWorkspace, an AgentRole or
  an AgentSkill is [trusted](README.md#who-is-trusted).
- **The agents read an issue's title and description whoever wrote them**, and as they stand when a turn
  starts. That is [by design](README.md#what-the-agents-read): whoever labels the issue and approves
  its plan checks them.
- **An agent runs commands** where its role allows `Bash`.
- **What [Known gaps](README.md#known-gaps) lists.** That a gap reaches further than it says is worth a
  report.
- **A fault of something we did not write**: the agent a runner image brings, OPA, agentgateway, your
  LLM provider, your tracker or your code host. Its maker is the one to tell; tell us too if the
  operator makes it worse or could guard against it.
