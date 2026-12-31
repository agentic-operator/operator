# Upgrading

What each release changes for you, newest first: the action, if any, then what you will see.
The procedure for every upgrade is the README's [Upgrade](../README.md#upgrade).

Each section is also that release's notes on GitHub, which is why its links are whole addresses.

## v0.30.1

Nothing to change. As at every upgrade, rebuild your own runtimes' images, now
`FROM ghcr.io/agentic-operator/runner-claude-agent:0.30.1`.

- **The issue says when there is no plan.** A planner could tell its plan in words and leave out
  its steps: the comment read like a plan, none stood, and the approval command only had the issue
  planned again. The planner is now asked for its steps in the same turn. If a planning turn still
  leaves no plan, its comment says under the planner's text "There is no plan yet" or, after a
  finished one, "There is no new plan", and what a comment does from there. A plan that waits for
  approval is shown again, as before. If the issue's budget is spent, the comment says which moves
  wait until it is raised. Your planner's prompt can stay as it is.
- **A turn that cost less than a cent says how much**, such as `~0.0049 USD`. It read `~0.00 USD`, as
  a turn that cost nothing does.

## v0.30.0

The first public release. If you are new, start with the README's
[Quick start](https://github.com/agentic-operator/operator/blob/v0.30.0/README.md#quick-start). What follows is for whoever ran one of the
private releases before it.

**The order matters this time.** The resources have a new API group, so this release's operator
does not see the ones you have, and only the old operator can let go of them. An open issue keeps
its thread and its branch, and is planned again.

1. **With the old release still running, delete your workspaces**, which takes their
   conversations along. With ArgoCD, take them out of Git and sync with prune. Go on once the
   second command finds nothing.

   ```bash
   kubectl delete agentworkspaces.agentic-operator.dev --all -A
   kubectl get agentworkspaces.agentic-operator.dev,agentconversations.agentic-operator.dev -A
   ```

2. **Apply the new CRDs, then upgrade the chart**, from its new address:
   `oci://ghcr.io/agentic-operator/charts/agentic-operator`. Keep the old CRDs until the upgrade
   has run: without them Helm refuses it.
3. **Delete the old CRDs**, and with them the roles, skills and runtimes of the old group:

   ```bash
   kubectl delete crd agentconversations.agentic-operator.dev agentroles.agentic-operator.dev \
     agentruntimes.agentic-operator.dev agentskills.agentic-operator.dev \
     agentworkspaces.agentic-operator.dev
   ```

4. **Apply your resources again, with the names below**, then take the trigger label off each open
   issue and put it back.

If a deletion in step 1 or 3 hangs, the old operator was gone before it. Let each workspace go by
hand, and each of the `agentconversations.agentic-operator.dev` in the same way:

```bash
kubectl patch agentworkspaces.agentic-operator.dev <name> -n <namespace> --type=merge \
  -p '{"metadata":{"finalizers":null}}'
```

- **The API group is `agentic-operator.github.io`**, no longer `agentic-operator.dev`: change the
  `apiVersion` of every manifest to `agentic-operator.github.io/v1alpha1`, and anything of yours
  that selects on our labels, such as `agentic-operator.github.io/runtime` on a turn's pod.
- **`claude-code` is now `claude-agent`**, named for Anthropic's Agent SDK, which still runs Claude
  Code: in an AgentRuntime's `agent`, and in `runtimeName` where a workspace names the chart's
  runtime. Rebuild your own runtimes' images
  `FROM ghcr.io/agentic-operator/runner-claude-agent:0.30.0`.
- **Chart and images are public, at new addresses:** `ghcr.io/agentic-operator/operator`,
  `receiver`, `broker` and `runner-claude-agent`. Drop `image.registry` and any image name you
  copied into your values, and the pull secret unless an image of your own needs it.
- **The model gateway's image comes from its maker**, `cr.agentgateway.dev/agentgateway`, at the
  build the chart pins; we publish no copy. `gateway.image` and `image.gateway` are gone, and an
  install or upgrade that still sets one fails, naming it: `--reuse-values` does. If your nodes
  pull through a mirror, add that registry to it.
- **Only a `member` and above are heard.** Comments by an account your workspace's `authority`
  map grades `none` -- without a map, GitLab's planners, reporters, guests and everyone who is not a
  member -- are no longer given to the agents, and get no reply on the issue; the decision log keeps
  them. In a flow of your own, a rule with `as: labeller` or `as: plan-approver` no longer lets such
  an account start anything either. If such people take part in your issues, map their role to
  `member`. The operator's own comments are read whatever its role, but it knows them by their
  account: if its token got a new account while issues were under way, leave the old one's id in
  `operatorAccountIdentifier` until they are closed. An issue's own title and description are still
  read whoever wrote them: checking them is the job of whoever labels the issue and approves its
  plan ([Authority](https://github.com/agentic-operator/operator/blob/v0.30.0/README.md#authority)).
- **Internal notes are left out**, whoever wrote them: they wake nothing, and no agent reads
  them.
- **A fork's merge request is left alone.** One from a branch named like an issue's was taken for the
  agents' own: retitled, described anew and announced on the issue as their work.
- **The runner has the Agent SDK 0.2.205 and its Claude Code 2.1.358** (were 0.2.106 and 2.1.185;
  this fixes CVE-2026-96620). In your roles' `agentOptions` it changes three things:
  - Without an `effort`, Claude Fable 5.2, Mythos 5.2, Opus 5.5, Sonnet 5.5 and Haiku 5.5 now work
    at `medium`, no longer at `high`: more quickly and for less, thinking less. Set `effort: high`
    to keep what you had.
  - Claude Code now uses the whole context window of Claude Opus 4.7 and every model since, a
    million tokens, where it counted on 200,000, so a very long turn's last calls can cost more.
    `CLAUDE_CODE_DISABLE_1M_CONTEXT: "1"` in `env` keeps the old limit.
  - `skills` takes exact names: a wildcard such as `plugin:*` now fails the turn. Write `all`, or
    put `Skill(plugin:*)` in `allowed_tools`.
- **Agents run nothing in the background.** Claude Code's `run_in_background` is off, so that an
  agent waits for its subagents and its turn cap holds. A prompt or skill of yours that has a server
  started that way: have it started with `&`.
- **The images hold no pip.** A runtime image of yours that installs with it needs
  `RUN python -m ensurepip --default-pip` first; an agent working in the runner image makes itself
  a virtual environment, `python -m venv`, which brings one.
- **An `@/path` in an issue opens no file.** Claude Code used to replace it, before the agent read
  the issue, with that file of the agent's pod.
- **Let bodies of 25 MiB through to the receiver**, whatever stands before it, the chart's own
  ingress included: ingress-nginx stops at 1 MiB unless an annotation says otherwise, and GitLab
  does not send a refused webhook again ([The webhook](https://github.com/agentic-operator/operator/blob/v0.30.0/README.md#the-webhook)). The receiver
  itself now refuses more than that.
- **A workspace that cannot take webhooks answers `404`**, as one that does not exist does; it
  answered `400`, `500` or `502`. The reason is in the receiver's log: `refused a webhook`. One
  whose signing token is empty is among them, and shows it in `SecretsResolvable`: until now it took
  anyone's webhooks.
- **The release namespace can enforce Kubernetes' `restricted` Pod Security Standard**: the
  operator's and the receiver's containers now meet it, as the other pods did.
- **Each issue's spend starts from zero**, its cap with it: the count goes with its workspace.
- **Agents commit as `agent@agentic-operator.github.io`**. It matters only if your code host has a
  rule on which addresses may commit.
