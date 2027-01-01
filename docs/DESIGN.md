# Design

For maintainers: why agentic-operator is built the way it is, where each responsibility lives,
and what was deliberately left out. What it does and how to run it is the
[README](../README.md); this does not repeat it.

**Contents** -- [Principles](#principles) · [Architecture](#architecture) ·
[The decision policy](#the-decision-policy) · [Authority](#authority) ·
[Plans and steps](#plans-and-steps) · [Turns](#turns) · [The broker](#the-broker) ·
[The model gateway](#the-model-gateway) · [Skills](#skills) · [Providers](#providers) ·
[Conditions](#conditions) · [Audit logs](#audit-logs) · [Threat model](#threat-model) ·
[Build and release](#build-and-release) · [Deliberately not built](#deliberately-not-built)

## Principles

- **The tracker owns "finished".** The issue thread and the branch are the record; the
  AgentConversation is the control plane's view of them, deleted when the issue is resolved.
- **One turn is one Job.** Nothing waits in a pod for a person, so a conversation can wait days
  at no cost, and a turn's failure is a Job's, visible to Kubernetes.
- **Decisions are policy, not code.** What happens next is the flow's answer; the operator names
  the event, gathers the facts, asks, and carries the answer out. The mechanism around the
  question is fixed.
- **One writer per field.** The broker writes only `status.lastTurn`, a runner's report, checked
  against the pod's own turn, and `status.lastPush`, each push it relayed that the code host
  took; the operator then takes the comment out of the report and records the posted one's id.
  Everything else on the conversation is the operator's, written from the policy's answer.
- **What the operator states, it knows.** A fact said in the operator's voice -- a push, a merge
  request updated -- comes from the code host or the broker, never from the pod the agent
  shares: the agent's own words are signed as its role's (#35).
- **Fail closed, and say so.** OPA unreachable, an option the SDK would reject, a skill that will
  not install: nothing starts, and the reason is on the issue or in a condition, not only in a
  log.
- **A control that does not control is worse than none.** A field that validates and does
  nothing is listed in the README's [Not built](../README.md#not-built), or removed.

## Architecture

| Component | Holds | Never |
|---|---|---|
| receiver | the webhook secret | calls the tracker; reads a token |
| operator (kopf) | the tracker and code-host tokens, the comment-signing key; it mints each issue's model key and writes the gateway's file | runs an agent |
| OPA (sidecar) | the catalog, the flow, the engine and validator | listens beyond its pod's loopback |
| broker | nothing at rest; reads a workspace's code-host token for each request it forwards | serves a pod that is not its conversation's current turn; pushes anything but that conversation's branch; tunnels to a host the chart does not list |
| model gateway | the LLM provider's key; each open issue's key's hash; every issue's spend | takes a call outside the issue's models and budget; serves its admin API to any pod but the operator's; reaches anything but DNS and the provider's API |
| runner (Job) | its turn's input; its issue's model key, through env, good at the gateway only; a token only the broker takes | reaches anything but the gateway and the broker |

A webhook becomes an AgentConversation, with the labeller in `spec.triggeredBy`, because a
label leaves no trace in the thread. The operator owns every decision: it looks people up with
the tracker token, starts runner Jobs with their input, posts each turn's comment, approvals and
refusals, and opens the merge request. A turn's model calls go through the model gateway; its
git, its skills, its report and its web fetch through the broker. A conversation owns its
volume, its turns' inputs and its Jobs by explicit adoption -- never kopf's implicit owner, which
from the Job watch would be the previous turn's Job -- so deleting it removes them. A deleted
issue sends no webhook and orphans its conversation (#13).

## The decision policy

Three parts. The **catalog** -- states, events, facts, roles, runs -- is the operator's
vocabulary, versioned with it. The **flow**, rules in that vocabulary, is whoever runs the
operator's (`policy.flow`). The **engine and validator**, Rego, are the operator's. OPA runs
beside the operator because the flow is data an admin can read whole, and the validator can then
prove things about it before it decides anything: it tries every state the flow reaches, every
event and every combination of facts, and refuses a gap, an ambiguity, a loop nobody acts in,
or a move that leaves a conversation running with nothing running. The
[floor](../README.md#the-floor) holds whatever the flow says.

The OPA build is the chart's, not a value. The policy's tests run on one build -- the dev image's
and the operator's test stage's -- and the chart runs that build, so no deploy decides on a build no
test ran on. It is public, so the check before a deploy, which runs as the namespace's default
ServiceAccount, needs no pull secret. A cluster that pulls through a mirror configures that
in its container runtime. OPA asks GitHub for its own newest version when it starts and every few
hours, by its default, and nothing reads the answer (#88); the README says so where it says what
leaves the cluster.

The mechanism around the question is fixed, in `operator/decide.py`:

1. Name the event and whose act it was (`policy/events.py`) -- for a comment, what people have
   said [since the operator last spoke](#authority); gather the facts (`policy/facts.py`).
2. Ask. An answer that rests on a person is `needs-person`: look them up (`policy/people.py`)
   and ask again with their standing.
3. Before a move a person caused, or one that starts a turn, check the thread; an edited agent
   comment becomes `thread-edited`, asked in its place.
4. **Announce, then record**: post what must be said -- an approval, a refusal, a halt -- then
   write the move, then start the Job. A comment that fails to post writes nothing, so a lost
   "Plan approved" cannot let a later comment re-read the same command as new. A turn's own
   comment is posted when its Job has ended, before anything is decided on its outcome. A
   planner turn that wrote no plan first asks the flow where its outcome leads, to say in that
   comment what each move does there.
5. After a turn's outcome, ask again with `turn-ended`, in the state the outcome moved to. An
   automatic start that is refused therefore leaves the conversation parked, never running with
   nothing running.

Writes are guarded on the state and turn they were decided from; a write overtaken by another
is logged `superseded` and not carried out. What people are told about their next move is the
engine's `guidance`, so messages describe the flow that runs, not the default.

## Authority

A driver reports **facts** ("this account is a GitLab developer"); the workspace sets
**policy** ("a developer may request work"). Putting the policy in the driver would be an
opinion about someone else's organisation -- plenty of teams keep product managers as Reporters
so they direct work without pushing. So the map's keys are the tracker's own words, inside the
tracker block, and a map replaces the default rather than merging: a partial map grants nothing
to the levels it leaves out. An unmapped role is ignored and logged, never granted.

Authority is read from the tracker, never the code host: the commenter's id is a tracker id, and
mapping it to a code-host account would need an identity layer that does not exist. It is not
scoped per agent role ("may request UX but not backend"); the approval gate already decides
whether work should happen.

Every act that spends is attributed. A comment names its author; the label's applier is recorded
on the conversation; a step that advances by itself runs on whoever released the plan. A refusal
answers one request and leaves the conversation as it was: ending it would let anyone who may
comment stop the work for good.

**Whoever is graded `none` is not heard.** A public project lets anyone comment. What such an
account writes moves nothing, reaches no agent, and gets no answer on the issue, or anyone could
have the operator comment without end; the decision log and the conversation's status keep what it
asked for. Nor does it move anything where a flow rests a step on the labeller or the plan's
approver: that lets any colleague go on, not anyone at all, so the policy is asked about whoever
acted before whoever the rule names. Who is a `member` is the admin's to say, in the workspace's
map: there is no second setting. A role too low for what was asked is still answered -- a
colleague's, who should learn why. An account is looked up once per wake, and holds the role it has
then, whenever it wrote. When the tracker does not say, no turn starts: left out, a colleague's
correction would be lost without a word; read, it could be a stranger's.

**A comment asks until the operator speaks again.** The operator ends every turn with a comment --
one of its own where the turn left none, its runner lost -- and answers what it refuses, so what
stands before its last one was acted on, answered or read. The one who asked was once whoever had
commented last, however long before: a comment deleted before it was read, or an old one edited, by
anyone at all, moved the work on with a colleague's authority. Of what stands after, an approval
command counts before the latest comment, and a stranger's counts only when nobody else spoke, to be
refused and logged: nobody can talk over an approval. The cost is that a comment made while a turn
runs starts nothing by itself; the next turn reads it.

**An internal note is nobody's request.** Whatever an agent writes, everyone who can read
the issue can read, and it could repeat there what only the project's team was told. So the
driver leaves such notes out of the thread, whoever wrote them, and out of what wakes the
operator.

The operator's own account never stands, whatever its role: the account the workspace
names as its own, and the one the tracker token acts as, so a wrong or missing identifier cannot
lend the operator a role. Whoever holds the token, or wrote a `/label` an agent's text once
carried, is nobody the operator can credit. To the policy that account holds `none`, which
no flow may require, so it is refused as any role short of a rule's is, and the refusal says
whose account it was. Its comments are never asked about: the receiver skips the named
account's, and the operator the token's own, since refusing one would post a comment of its own,
handed back in turn, without end.

## Plans and steps

**The planner is a role**, not its own type: it is configured, staffed and paid for like any
other, and its prompt is the consumer's. What it returns is the operator's contract
(`models/plan.py`), provider-neutral: a model's structured-output feature is one way to produce
it, not the contract. Every rule a plan must follow is in the schema's field descriptions,
because a rule the planner meets only as a rejection costs a turn to learn. A rejected plan's
reasons go back to it. It may not supply a step's order, model, state or spend -- one writer per
field.

**That there is no plan is said in the operator's words.** A planner may answer without one: it
has questions, or sees nothing to do. It says so with an empty list of steps, and the list is a
required field: when it could be left out, a planner told its plan in the summary alone, was taken to
be asking, and people waited for a plan nobody held (#94). Required, a list left out is asked for in
the same turn, since Claude Code holds the answer to the schema. What the summary says is still the
model's, so under it, when a planning turn wrote no plan, the operator says what that leaves: the
plan that still stands, or none, and what each move does from there. Once the issue has spent its
budget, no turn starts before somebody raises it, so that stands before the moves that start one. A
field of its own for questions was left out: it would be a second signal, and the two can contradict
each other.

**Steps are addressed by position.** A role may appear twice in a plan; looking a step up by
role and level found the first of two every time.

**Staffing is advertised, not enforced.** Any role in the namespace may be staffed; each says
when to involve it in `triageHints`. An allow-list would be a second catalogue to keep in step,
and a required-list either wasteful or more machinery than the problem. What catches an omission
is the plan comment naming who was staffed, before anything runs.

**Approval is two mechanical tests, no model**: the comment is exactly the command, and its
author's role is enough. A model deciding what unlocks spending would be a gate in name only.
Comments, not labels, because a label adds a second gate -- the tracker's labelling permission --
that the operator cannot see or report. Only a comment after the operator's latest counts, and
consent is cleared when the plan is rewritten.

**An approval approves the plan the thread shows.** A revision the planner does not write
-- rejected, a question instead, a turn cut off -- leaves the plan that stood, and a `/go` after
it approved a plan last shown several comments up. So that turn's comment, the operator's
latest, shows the plan still standing and what each move does with it. The moves are the flow's
(`messages.next_steps`), asked for where the outcome leads before the decision, since the turn's
comment is posted before anything follows from it; a flow that cannot be asked holds the comment.

**A plan is shown whole.** The agent's text in a turn's comment is bounded (6000 characters):
nothing else limits it, and it rides in the conversation's status until it is posted. A plan is not
that text. It travels whole in the report's `plan` -- held to what a plan may be, by the runner that
writes it and the broker that takes it -- and the operator draws it from there beside the text, a
proposed plan as a standing one, with one renderer. Appended to the text, as it once was, a long
plan was cut while the conversation kept every step, and an approval approved steps nobody was
shown. One condition (`apply.written_plan`) says both which plan the conversation takes and which
the comment shows, and a report that writes a plan is posted even with no text of its own: otherwise
the thread could show a plan an approval does not take, or none.

**A step is done when its agent says so.** An agent that stops to ask a question stops as
cleanly as one that finished, and the SDK reports both as success; so a work turn returns a
report (`runner/report.py`), `done` or `blocked`. Not saying is not done: the step waits for a
comment rather than failing a conversation no comment can restart.

**Moving on by itself** runs on the authority of whoever released the plan -- its approver, or
without a gate its labeller -- because nobody in the thread asked. The first step always needs a
person, so a plan is never started by a turn ending.

## Turns

**Image.** A turn runs in its workspace's AgentRuntime's image -- `spec.runtimeName`, else
the chart's `claude-agent` -- read when the turn is prepared, so a runtime changed or removed counts
from the next turn, and a missing one starts no turn (`runtime-missing`). Runtimes are
cluster-scoped and the cluster admins': the image is the code beside the turn's credentials, so
a namespace's users choose among the runtimes offered and add none. No command comes with one:
the Job runs `agentic-runner`, which an image built `FROM` the runner image has. The pod is
labelled with its runtime, for the broker's refusal below and for `kubectl`.

**Input.** Everything a turn needs -- the issue and its thread, the workspace, the role, the
planner's role catalogue, the step's objective, the skills, the model, the branch and the money left
-- is read by the operator as it starts the turn (`operator/turn_input.py`), into a Secret the Job
mounts read-only (`models/turn.py`). So the runner calls no tracker, and the tracker's token and the
signing key never enter its pod, where the agent could read them. A Secret, not a ConfigMap: it
holds the issue's text -- a confidential issue's too -- and the role's `agentOptions`, which a
ConfigMap would show to anyone who may `view` the namespace, and which at-rest encryption usually
covers only in Secrets; as base64 its request also stays ASCII, so a thread in another script cannot
outgrow what the API server accepts. Not a custom resource either: the runner would read that
through the API, where its ServiceAccount -- one per role, shared by every conversation -- could
read every turn's. Mounted, a pod sees only its own, and reads it without any token at all: the
kubelet mounts it. The thread is the one the operator's integrity check just read, each comment's
speaker rendered with the key: an edit made after that reaches no agent before the next check. It
holds the comments of [a `member` and above](#authority) alone, and the prompt says so: an agent
asked about one it does not see asks for it to be quoted. Like the check, the speaker reads a marker
only on the operator's own comments: anyone else's -- a forgery, or a person's copy of one of ours
-- is that person's. No turn starts on an edited thread -- a new conversation's first
included, whose thread a reopened issue shares with the conversation before it, and where the flow
answers no edit, so the operator refuses (`thread-edited`) and the issue says which comment. The
Secret is named by turn, `<conversation>-t<turn>-input`, so a pod never mounts the turn before it;
written before the Job, so the pod never waits; owned by the conversation and deleted once the
turn's comment is posted -- not owned by the Job, which would need the Job's uid first and be gone
an hour after it, while the operator still signs from it. A Secret holds a mebibyte: the thread's
oldest comments are left out to fit, and the prompt says how many; an issue that does not fit
without any is refused (`too-large`).

**The agent's run** (`runner/main.py`, `_run_agent`) ends with the last report it makes. The
agent waits for its subagents and commands (`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`). Left to
itself Claude Code runs a subagent beside its agent, which reports at once, on work nobody has
looked at yet, and is woken when the subagent is done, its turns counted afresh: started one
after another, subagents would carry a turn past any `max_turns`. A workflow of agents runs
beside its agent all the same. The turn waits for it and takes the report made after it; an agent
that makes none then has not reported, and only the issue's cap bounds how often it is woken so.
What else is left running, a watch on a server's log, is not waited for, and is stopped with the
run. That is the SDK's client with `wait_for_background_agents`; its `query()` waits for the
watch as well. The turn's comment is what its agent wrote, never what a subagent did
(`parent_tool_use_id`); its tokens and searches are the whole run's. The prompt is taken as it is
written (`verbatim_prompts`): Claude Code otherwise reads the file that an `@/path` in it names
and hands the model what it holds, whatever tools the role may use, so an issue's text could read
the agent's pod. A role changes none of this.

**Reporting.** The runner first asks the broker which turn it takes the pod for (`GET /whoami`):
before it reads its input, which a runner of another release may not be able to
([Release](#the-broker)), and before it starts the agent. It stops unless that is the turn its input
describes -- conversation, turn, step, role and branch. Its report goes through the broker after the
turn's money is spent, so a pod the broker would not take, a broker the network policy blocks, or a
turn the operator never recorded must fail the turn before that, not after: a report that cannot be
written leaves the spend unrecorded and the cap short of it. The operator records a turn just after
it creates the turn's Job, so a fast pod can ask first: the broker answers that with `409`, and the
runner asks again for a minute. It waits as long for a broker it cannot reach: a CNI may apply a new
pod's network policy a few seconds after the pod starts, refusing its connections until then --
k3s's does.

**Comments.** The runner reports its comment's text; the operator posts it when the Job has
ended, before the outcome is decided, so the issue hears every turn whatever the flow then does.
Under the role's name and level, signed with a marker whose `turn` is the conversation's, from
the input it wrote, never from the report, which comes from the agent's pod; the spend is what
[the model gateway](#the-model-gateway) counted for the turn. The report carries no amount:
when the gateway cannot be read the comment says so, and the next reading counts the turn, in the
next turn's share -- nothing can tell the two apart. Then it clears the text and records the
comment's id on the report -- and the gateway's count, so the report says what the comment says --
and the outcome's fold copies it to the step: a report that still holds text has not been
posted, so a decision asked again posts nothing again, and the report is read again just before
posting, so a wake holding an older read posts nothing either. A comment that cannot be posted
-- the tracker refuses it, the key cannot be read -- holds the outcome: `status.message` says
why, and the next wake, within five minutes, tries again. Only a post that lands just before
the operator stops, or while a second wake posts the same turn, can be said twice. The operator
refuses to start on an AgentConversation CRD that does not declare every report field: its
schema would prune the comment on write, without an error.

**Delivery.** The runner commits whatever the agent left and pushes after every turn, through
the broker, so the work is on the code host however the turn ended. It keeps local commits the
remote never got, fast-forwards to what someone else pushed, and stops the turn on a branch that
went two ways. A role that may only read the repository pushes nothing: what its agent changed is
undone at the turn's end, from the commit the turn began on, so the next turn that may push --
which shares the volume -- does not push it. A turn's report names the commits it added beyond
what the code host's branch held when it fetched; whether it pushed at all is the broker's to say.
The agent is told what is pushed is said below its comment -- the operator adds the
commit the broker saw -- and so not to say it itself (#35).

**The merge request.** The operator opens it when the plan is complete and the code host's branch
has commits beyond the base, asked of the code host itself: a plan whose last step only read the
repository still hands over the branch. A plan that completes again announces it again only once a
turn's push has moved the branch past the commit the issue was last told it shows
(`status.mergeRequestCommit`): a planner answering a question on a finished plan announced an update
every time. A merge request a person closed is opened anew, and said ready, not updated. With
the code-host token: an agent never decides its work is ready for review. Its description lists the
branch's commits, as the code host has them, in a code block, so a commit titled "Closes #42" closes
nothing. A fork's merge request is left alone, whatever its branch is called: GitLab lists it with
the project's own, and taken for the agents' it had a stranger's code announced as their work (S37).

**Budget.** The cap is converted to USD and held by the model gateway on the issue's key, every
call, as a bound the agent cannot remove -- for all but the fee of searches it makes outside its
CLI. The call that crosses it completes and the next is refused, 429; Claude Code retries that for
about three minutes and ends the turn in error, and the runner, asking the gateway once as the turn
ends, reports it stopped at the cap (`runner/main.py`, `_at_cap`). Claude Code is given no budget of
its own: it prices each call itself, and a model newer than it is at a fallback, the network
it would learn the price from being closed to it. It once priced `claude-haiku-5-5` fifty times
over: turns stopped at a fiftieth of the money left, and their comments quoted the fiftyfold figure.
The runner reports no amount at all: what a turn spent is the gateway's count. A conversation with
nothing left starts no turn and says why on the issue. What is left is the cap less the gateway's
count of the issue's key, which outlives its conversations, and less its reported web searches: a
closed and reopened issue does not get its cap again ([the model gateway](#the-model-gateway)).

**Watching runners.** The runner reports its own outcome, crashes included. What kills it
outright -- an OOM kill, an eviction, the Job's deadline -- it cannot report, so the operator
watches its Jobs: a Job event wakes the conversation, and the decision is made from the state and
the current Job as they stand, which makes duplicate and late events harmless. A Job that ended
with no report for its turn is `runner-lost`. A five-minute timer catches what an operator down
at the time missed. A turn is never retried (`backoffLimit: 0`): a second pod ran the same turn
on the same allowance, past the cap, with the first one's spend lost. The SDK raises after
an error result; the runner reports from that result, spend included. What a lost turn
spent is the gateway's count of it.

**A turn that broke.** When a turn's outcome stops the work, the issue says so -- **The work
stopped.**, why, and that closing and reopening starts over -- before the move is recorded, like
every announcement. Why, for a lost runner, is what Kubernetes kept: the Job's deadline,
then its pod while there is one -- `OOMKilled` with the memory limit, an eviction or a
`DisruptionTarget` -- which is why the operator may list pods. Without the pod, the likely
causes are named, not guessed between. For a runner that reported an error, its detail is shown
fenced and bounded: it is the pod's word. A comment or a label on a conversation that has
stopped is answered with the same way out, but only a person's: the token's own account, not the
configured identifier, decides whose a comment is -- with that identifier wrong, the receiver
hands the operator its own answer back, and it would answer without end.

## The broker

What a turn's pod does beyond itself, done for it (`broker/`): git, the workspace's skills and
the turn's report. So the pod holds no code-host token and no token the API server takes --
`automountServiceAccountToken: false`, and the runner Role is gone -- and an agent in it cannot
write another conversation's status, approve its own plan or push anywhere but its branch.
It runs its own image, `broker`, as `agentic-broker`.

**Who is calling.** The pod's one token is a projected ServiceAccount token for the audience
`agentic-broker` (`common/jobs.py`), which the API server refuses. The broker asks the API
server to review it for that audience, and checks the audience it names back -- an authenticator
that ignores audiences would review a token for any. The review names the pod it is bound to;
the rest follows ownership Kubernetes keeps (`broker/identity.py`): the pod's controlling Job,
that Job's controlling conversation, matched by uid -- so a pod of a deleted conversation of the
same name, still running when the issue is reopened, is not its turn. The pod's `turn` label must
be the conversation's current turn, running; before the operator has recorded it the answer is
`409`, which the runner waits on. The step is the plan step the operator recorded that Job on,
none on a planning turn; the role is that step's, or the workspace's planner; what the turn may
do with the repository is that AgentRole's `capabilities.scm`, read now, and a value the broker
does not know gives no access. The branch it may push is worked out from the workspace's
`branchPrefix` and the work item, never taken from the status: a report writes `status.branch`,
so a branch taken from it would let a turn move the branch the next turn may push. No
conversation label on the pod: its owners name it, and a label's value is shorter than a name.
Nothing is cached: every request is answered from the cluster as it is.

**Release.** Every runner names its release (`X-Agentic-Runner-Version`) when it asks who it is
and when it reports -- its git and skill fetches carry only its token -- and the broker serves
only its own there: an image built `FROM` an older runner and not rebuilt would run an old
runner under a new operator, whose report this broker may not read. A mismatch -- or no header,
from a runner older than the check -- is refused at `/whoami`, the runner's first call, before
anything is spent; the broker first writes the turn's report, `turn-errored`, whose comment names
both releases, the pod's image and runtime, and this release's runner image to rebuild `FROM`
(`RUNNER_BASE_IMAGE`). A mismatched runner's later report is refused too, so the crash it reports
next does not replace that; a report from a runner the broker never refused is read, so a turn
in flight across an upgrade, which asked the old broker, keeps its work and spend. `403`, which
the runner takes as final: `409` already means a turn
not recorded yet. Releases compare as exact strings, the `AGENTIC_OPERATOR_VERSION` an image
carries from the one it was built `FROM`. The agent in the pod holds the same token, and a
call it makes without the header is refused the same way, its turn's report replaced by the
refusal's until the runner reports at the end -- the operator reads a report only once the
Job has ended -- which it could already do through `/report`. The runtime's `agent` is not
checked against the image: with one agent no image can mismatch it.

**Git.** Smart HTTP at `/git/<conversation>`, forwarded to `http_url_to_repo` with the code-host
token (`AgentWorkspaceSpec.code_host_token_ref`, the merge request's too). A fetch is allowed to
a role that may read or write. A push is read up to its commands (`broker/pktline.py`): every ref
must be `refs/heads/<branch>`, not deleted; one ref refused refuses the push, answered as
receive-pack answers, in the side-band git asked for -- so git says `[remote rejected] ... (not
this issue's branch ...)` -- and the code host sees no push at all. A force-push of the branch
passes. A push asks the code host for nothing but the push: GitLab acts on a push's
options -- a merge request opened and set to merge itself, CI variables, secret detection
skipped -- with the code-host token. So the capabilities are read as git writes them, a space
then printable words one space apart on the first command alone, because git's receive-pack
reads more loosely (a tab between words, a list a second NUL cuts short, capabilities on a later
command); and only what git's push writes is let through, word for word
(`pktline.CAPABILITIES`), since receive-pack takes `side-band-64k=1` for `side-band-64k` and the
broker reads the code host's answer in the shape it asked for. Anything else, `push-options`
among it, refuses the push by name -- closed to what git or a code host adds, at the cost of
refusing a newer git's pushes until it is allowed here. The runner's own push clears
`push.pushOption`, which an agent can write into the checkout's config. What a commit says is
not a push's option: GitLab still skips a pipeline for `[skip ci]` in a commit message, which
the merge request shows the reviewer. A push without commands is git's probe before a body too
large to resend, and is forwarded. Bodies stream both ways, chunked or not -- but for the code
host's answer to a push, which is read whole before git hears it: its report-status, in the
side-band git asked for, says whether the branch moved (`pktline.landed`), and the broker
records it as `status.lastPush` -- the turn and the commit -- while the turn is still current.
The answer is relayed whatever is recorded: the branch is where the code host put it, and a
client gone by then does not undo it. A code host's compressed answer is relayed decoded. No
redirect is followed (git would follow it around the broker), no dumb HTTP or LFS is routed, and
a push git compressed is refused unread.
The runner sends its token per command, scoped by URL in the command's environment, never in the
repository's config.

**Skills.** `/skills/<name>` forwards a fetch to the repository of an AgentSkill the workspace
lists, without any credential: the repositories are public.

**The report.** `POST /report` takes the TurnReport (`broker/report.py`) and writes it as the
conversation's `status.lastTurn`, and nothing else -- re-checking inside the guarded write that the
turn is still current. The agent can send one too, so what the operator could not carry out is
refused: kept, it would leave the conversation running for good. That is a field the schema lacks,
at any depth (the CRD models keep what they do not know); an outcome the catalog has not for this
kind of turn, a planning turn or a step's, `runner-lost` included; tokens or searches below zero,
which would lower the spend the cap is held against, or from 2^53 up; a plan outside the planner's
contract (`models/plan.py`); and a report over 192 KiB, since the operator writes its detail and its
plan again beside it, the API server writes some characters as six bytes, and etcd takes 1.5 MiB an
object. Refused as well: another turn, step or branch than the pod's, and a `commentId`, which is
the operator's and would read as already posted. What an agent or a repository makes long is cut
instead, by the runner and by the broker again (`common/text.py`): the comment's text, the detail,
each reason, and the commits, to the newest 50 and 200 characters of each. What the turn cost is not
its pod's word: the only amount a report may name is 0, for an agent that never ran, and the
currency is the workspace's. Nor is `pushed`: true when `status.lastPush` is this turn's, whatever
the report says, and the report's commits are kept only beside it.

**`capabilities.scm`.** `write` clones, fetches and pushes. `read` clones and fetches; its agent's
changes are undone and its push refused. `none` gets no checkout: the broker refuses its fetch,
and its pod gets a scratch volume instead of the conversation's, since the checkout earlier turns
left there is the repository. Turns still share the volume otherwise (#30).

**RBAC.** Namespaced, where the runners run: get pods, jobs, conversations, workspaces, roles,
AgentSkills and Secrets; patch conversations' status. Secret names are the workspace's, so
`resourceNames` cannot narrow them -- the receiver's reach (#2). One rule is cluster-scoped,
because a TokenReview is: create tokenreviews, which tells it whom a token was issued to and
lets it use none.

**Web fetch** (`broker/fetch.py`, port 3128). Claude Code's WebFetch runs in the pod, and the pod
reaches nothing but the gateway and the broker, so the CLI is pointed at this CONNECT proxy, the
pod's token its password. A tunnel opens only for a pod the broker takes, by the same review as
every call -- reviewed before anything else, so a pod without it learns nothing of the list -- to
a host the chart lists (`broker.fetchHosts`: exact names, or `*.` for any subdomain, never the
name itself; empty by default, which refuses every fetch), on 443, at a public address: every
address the name resolves to must be global, and the address checked is the address dialled, so
an answer that changes in between (DNS rebinding) cannot reach the cluster or a cloud's metadata.
TLS stays end to end: the broker sees the host, never the page. One log line per request --
conversation, turn, host, what was decided -- never the token. A host where anyone can post with
their own account -- github.com, gitlab.com, pastebins, a package registry that takes uploads --
does not belong on the list: an agent misled by an issue could post there, to an attacker's
account, what it read.

**Not built here.** A broker restart fails the turns in flight, as `turn-errored`; one replica is
enough for now. Pod to broker is plain HTTP inside the cluster: it carries the pod's token, good
nowhere else, while the code-host token goes from the broker to the code host over HTTPS.

## The model gateway

agentgateway v1.8.1, standalone, one replica, between every runner and the LLM provider --
Anthropic, the one built (`templates/gateway.yaml`, `operator/gateway.py`). The cluster pulls its
image from agentgateway's own registry, public, by the digest the chart pins
(`templates/_helpers.tpl`): an image of ours between would be a copy to publish again at every
release. The build is the chart's, not a value, as OPA's is: the operator writes this build's
configuration and reads its admin API, and its pod holds the provider's key, so no deploy runs a
build none of that was tried on. The key is read from the Secret the chart names
(`gateway.anthropicApiKeySecretRef`); no runner holds it. A turn's CLI calls the gateway with its
issue's own key (`ANTHROPIC_AUTH_TOKEN`), which it takes for the issue's models and budget only, and
it adds the provider's key to each call. With the broker's web fetch and the closed runner network,
it keeps every credential of the admin's out of the pod an agent runs in.

**The file is the operator's.** The operator renders the gateway's configuration into Secret
`<release>-gateway-config` -- at startup, before each launch, when a workspace changes, when a
conversation is deleted, and every minute -- and writes it only when it changed. The pod mounts
it whole, never by `subPath`, which the kubelet never updates; the gateway watches the file and
reloads it. In it:

- one route, `claude-*`, provider `anthropic`, its key the mounted file; `baseUrl` only when
  `gateway.anthropicBaseUrl` is set -- the end-to-end suite's stand-in, given with `/v1`, which
  Anthropic's paths go after;
- the attached form (`llm.gateways: [default]`): only there does a rule see the request's body;
- one key per open issue (`apiKey`, strict): its hash, `allowedModels` -- the workspace's levels'
  and every role's overrides', priced ones only -- and one lifetime USD budget, `issue`: the
  per-issue cap over fxRate, less what the issue's reported web searches cost (below), `Block`;
  with no cap, an `Audit` budget that never blocks and still counts;
- the request rule, a `require`, so an expression that cannot be evaluated refuses: `POST` to
  `/v1/messages` or `/v1/messages/count_tokens` only -- the gateway passes a request on to any
  other path, with the Anthropic key and uncounted, when its body names an allowed model, and a
  probe of the operator's own file saw it forward a file's deletion and a new session; `speed`,
  `inference_geo` and `service_tier` absent or standard -- fast mode costs 2x and US-only
  inference 1.1x what the gateway counts; no `mcp_servers`; and every tool a client tool,
  `custom`, or web search (`web_search_*`) -- code execution, web fetch and MCP toolsets run at
  Anthropic, out of the broker's sight. The rule sees `request.method`, `request.path`, which is
  without its query (the CLI's `?beta=true` passes), and every field of the body;
- the operator's price table (`operator/cost.py`) as an inline catalog: one table prices every
  call, the gateway's built-in one overlaid, never replaced (no `metadata` in ours);
- request logs off: no prompt or completion reaches the gateway's disk.

**The admin API is the operator's, by the network.** agentgateway's admin API -- a UI, its
configuration, each key's budgets, its log levels, live request traces, profiles and a shutdown,
none authenticated -- listens on the pod's network, port 15000, because the operator reads each
issue's spend there (`gateway.spent_usd`):
`GET /api/budgets/status?apiKeyName=<namespace>/<conversation>`, the key's `issue` budget, the
counter that also holds the issue to its cap -- never another path, never a redirect. The chart
sets the address by the container's `ADMIN_ADDR`, which agentgateway reads before its file, so
the operator's file never moves it, and no value does. What keeps
every other pod out is the gateway's NetworkPolicy, in `templates/gateway.yaml`, which no value
turns off (`networkPolicy.enabled` governs the runner's and the broker's): in, runner pods on
4000 and the operator's pod on 15000, nothing else, the metrics included; out, DNS, and TCP 443 at
the addresses Anthropic publishes for its API (`160.79.104.0/23`, `153.61.224.0/22`;
platform.claude.com/docs/en/api/ip-addresses says they do not change without notice) -- IPv4
only, as every rule of the chart's. A stand-in upstream needs a policy of its own beside it, as
the end-to-end suite's mocked model has. The gateway makes no call of its own: its one, a
catalog refresh, needs writable storage, and its storage is read-only.

The confinement is the CNI's: on one that does not enforce NetworkPolicy, every pod reaches the
admin API. Nor does a NetworkPolicy hold back the gateway's own node: a host-network pod or a
process there reaches the admin API whatever the policy says. That is accepted -- the policy is
the control, not a proxy of ours in front of the admin API, which v0.26.0-dev ran as the
`agentic-spend` sidecar. Probed on v1.8.1, 2026-12-16:
from another container, `/quitquitquit` stopped the gateway and `/logging` changed its levels;
its configuration and its dump hold each key's hash and budget, never the Anthropic key. Its
Prometheus metrics, which count cost too, are not read: they count by model and route, not by
key, and start from nothing when the pod restarts.

**One key per issue** (`operator/keys.py`). Secret `<conversation>-model-key`, 32 random bytes,
owned by the workspace: a conversation is named for its issue, so a reopened issue's new
conversation finds the same key, and the gateway, which counts by the key's hash, carries the
issue's count on. Listed only while its conversation exists; the Secrets of closed issues
stay until the workspace goes. Before the agent starts, the runner asks the gateway whether it
knows the key: model `claude-agentic-key-probe` matches the route and no key may use it, so a
known key gets 403 -- answered by the gateway itself, free -- an unknown one 401, a spent budget
429. 401 and 429 are asked again, every two seconds for two minutes: the kubelet takes a minute
or two to hand a rewritten file to the gateway, and a 429 then means the file still holds the cap
a person has since raised -- the operator starts no turn without money left. At the deadline the
turn ends errored, saying which.

**The gateway is the meter.** The operator reads each issue's count before it starts a turn
-- so a reopened issue's cap counts what it spent before -- and after one ends, the turn's share
being what the count moved past what was recorded, never below nothing. A turn that died is
counted too: the runner reports nothing, the gateway counted every call. The gateway answers only
for a key its file lists, and a closed issue's key leaves the file: a reopened issue's is listed
again only as its first turn launches, after the operator has decided to start it. So each
reading at a turn's end is also kept on the key's Secret, in USD (`keys.record`), and when the
gateway cannot say, the operator counts that -- never below what the conversation recorded. A
reopened issue past its cap is then refused at once, not started for the gateway to refuse once
its runner has waited for the key (S11), and its first turn's comment claims only that turn's
spend. What a runner reports counts only when neither can say, and the next reading corrects the
total. The CLI's
own figure is not trusted: it prices models it does not know as Opus, and an agent could
forge it.

**Web searches are counted from the turn's report.** Anthropic charges USD 0.01 a search on top of
tokens (`cost.WEB_SEARCH_USD`), and the gateway's catalog has no field for it. So the runner
reports the searches its CLI counted (`spend.webSearches`, from the result's usage), the operator
folds them into the conversation as it folds tokens, and the issue's spend is the gateway's count
plus their fee. They are kept on the key's Secret with each reading, so a reopened issue goes on
from them, and the key's budget at the gateway is its cap less what they cost, so the gateway
blocks where the operator would. A turn that died reported none; searches an agent makes by
calling the gateway itself are charged and never reported -- the one spend the cap does not
hold (S32; README.md#not-built).

**What the CLI is told** (`runner/main.py`, `_forced_env`), over whatever a role's env says: the
gateway's address and the issue's key; the turn's model for every alias the CLI resolves --
background work, subagents -- since the key allows the workspace's models only; web fetch through
the broker's proxy (`HTTPS_PROXY`, the pod's token its password) and the gateway and the broker
reached directly (`NO_PROXY`); telemetry, error reports and the self-updater off; and
nothing run in the background ([The agent's run](#turns)). A role's `ANTHROPIC_API_KEY` is
removed. The runner image's managed settings skip WebFetch's preflight,
which asks api.anthropic.com directly whether a host may be fetched: the closed network refuses
it, and the broker's list is the stricter answer.

**A model the price table lacks starts no turn** (`model-unpriced`): the gateway would serve it
uncounted, and the issue's key does not allow it.

**Verified against agentgateway v1.8.1 and the runner's CLI then (2.1.185)** before it was built:
the rendered file passes `--validate-only` and loads the inline catalog; a turn completes through
the gateway against a stand-in, which sees the Anthropic key only (`?beta=true` kept, the CLI's
headers forwarded); the charge from the catalog equals the CLI's; spend survives a restart (flushed
every 5 s and on shutdown); the call crossing the cap completes and the next gets 429, which the CLI
retries for about three minutes before the turn ends errored, and the runner asks the gateway
whether the cap was why; the budget is checked before the model and the rule, so an exhausted
key gets 429 for everything; an unknown key 401, a disallowed model 403, MCP servers, code execution
and the web fetch server tool 403, web search, client and custom tools through.

**Not built here.** One replica: a restart fails the turns in flight, as `turn-errored`, and a
crash loses at most five seconds of charges. Pod to gateway is plain HTTP inside the cluster: it
carries the issue's key, good at the gateway only. Providers beyond Anthropic come through each
one's own agent, the gateway passing its API through.

## Skills

An AgentSkill references its skills rather than holding them, so one resource upgrades every
workspace that lists it. Fetched through the broker; on the conversation's volume, beside the
checkout so the push never commits them (`runner/skills.py`):

```
<volume>/skills/<name>/source.git   the tag as fetched; its config records repository, version, commit
<volume>/skills/<name>/plugin/      what the agent loads, rebuilt from that commit every turn
<volume>/skills/.partial-<name>/    where a fetch happens; moved into place only once complete
```

- **Fetched only when it changed**, matching repository and version: fetching every turn would
  slow turns and run into the host's rate limits, and matching the version alone would make a
  repository change do nothing.
- **Rebuilt from the recorded commit every turn**, never from the volume's tag, which the agent
  can move. An agent that deliberately rewrites the copy and its record can still steer later
  turns -- no further than it can already, by leaving instructions on the branch.
- **Skills only**: a plugin's hooks run commands at session start (superpowers' tells every agent
  it must use its skills), so a repository contributes its `skills/` folder and nothing else.
- **No skills, no turn**: an agent without the skills its workspace lists is not the agent that
  was configured.

## Providers

A driver implements `TrackerProvider` or `SCMProvider` (`providers/base.py`): for a tracker, reading
the work item and comments, posting comments, an account's role and its own identity; for a code
host, the repository's address with the Authorization git over HTTPS takes for its token
(`git_remote`, the broker's), the default branch and opening the merge request. It maps its
tracker's webhooks onto three event kinds -- `triggered`, `commented`, `resolved` -- completely, so
the operator never sees a tracker's verbs. A distinction the operator needs comes back as a field,
not a kind: `labels_added`, because editing an issue that already carries the label is not a request
for work. A missing state is never read as closed, since resolving deletes the conversation and its
volume. It hands over only comments that everyone who can read the issue can read, and says an
account has no role only when the tracker says so: any other failure is raised, or an outage would
make strangers of colleagues. A role is asked for again for a few seconds first: each turn
needs everyone's who commented, and one that stays unknown starts none. No request waits for good:
GitLab's client library has no limit of its own, so the driver sets one, just over the minute after
which GitLab ends a request itself. GitLab's driver is the only one built (#27).

So what the operator is and does is written of "the tracker" and "the code host", here, in the
README and in the CRDs. GitLab is named for its driver's facts, in the examples, and where a page
says which drivers exist (`tests/test_docs.py` holds it).

What a driver posts is made inert first (`inert`): GitLab runs a line of a comment or a
description that starts with `/` and a command's name -- `/close`, `/label ~x`, `/clone
--with_notes other/project` -- as a quick action, with the rights of the token that posted it,
and keeps the text without that line. The GitLab driver puts a backslash before each such
line's `/`: Markdown for the same character, so the comment reads as written, where quoting the
line or setting it as code would show. It matches a line's shape, not GitLab's command names,
which grow with each release and edition; and every line, code blocks included, since a parser
of where blocks begin is one GitLab's own Markdown can disagree with -- the cost is a backslash
shown in a code block, where GitLab runs nothing. The operator makes a turn's comment inert
before it signs it: made inert only as the driver posts it, the tracker would keep a body the
signature does not match, and the next comment would halt the work as edited.

## Conditions

Every condition on a workspace is about an object it only names -- a Secret, a role, an
AgentSkill -- and creating that object does not touch the workspace. So the checks re-run on a
timer, every minute, and a condition is never latched. A workspace is patched only when a
condition, its message included, or its stamps (`observedGeneration`, `operatorVersion`) change:
a message names the fix -- the id to set, the Secret to create -- and one left as it was names
the fix for a state that has passed. A Warning Event is raised only when a condition's status or
reason changes, so Events stay worth reading.

One check asks the tracker: whether the account the workspace names as the operator's own is
the one its token acts as (`OperatorAccountMatchesToken`). A wrong id was silent, and the
receiver, the approval and the own-account guard all read it. A token's account never changes,
so the tracker is asked once per token -- the answer kept by the token's SHA-256, never the
token -- while the comparison runs every minute, and a failure is asked again. Each request has
ten seconds, less than the driver gives its others: the workspace's check, and every condition on
it, waits for the answer. What a rate limit makes it wait comes on top (#92). When the
tracker cannot say, the condition is `Unknown` and fails `Ready`, with the error's type and HTTP
status, not its text, which can carry the tracker's URL.

## Audit logs

What an agent does in a turn is the runner's to tell: it receives every message of the agent's
run from the SDK, and the issue comment is only the agent's own summary. At a workspace's
`auditLogsVerbosity` the runner writes them to stdout as JSON lines (`runner/audit.py`).

- **The cluster keeps them.** No store of ours and no UI: the cluster already runs a log
  pipeline, with its own retention and its own readers. A store of ours would be a second copy
  of the code and the issue text, with a second set of readers to get right.
- **Levels by what they expose.** `actions` exists so an admin can see what an agent touched
  without the cluster's logs holding the code: a tool's target, not what it wrote or returned.
  A target is the input's keys that name what the tool acts on, checked against the CLI the
  runner ships; a tool with none of them is logged by name. A command is its own target, so it
  is logged as written, up to 1,000 characters -- with any heredoc, inline script or commit
  message in it. Cutting a command's arguments would leave a record nobody can act on.
- **The record never costs the turn.** A record that cannot be written -- half an emoji the
  CLI's output cut, or anything else -- is a warning on the technical log, and the turn goes on
  to deliver and report its work. A record too large even with every value cut to its marker
  keeps only who and what it is: the cut must always end, since a loop here would hold the
  turn until its Job's deadline.
- **A logger of their own**, not the root's and not subject to `LOG_LEVEL`: turning the
  technical log down must not turn an audit off.
- **Redaction by shape.** The kubelet rotates the broker's token during a long turn, so a value
  read when the turn started would miss the next one; a JWT's shape does not. Values are
  redacted before they are cut, so a cut cannot leave half a secret behind.
- **One record, one line.** containerd splits a log line over 16 KiB into parts that a collector
  may store as separate lines, none of them JSON. The record's longest values are cut until it
  fits, each saying how much was left out. A size setting would be one the runtime overrides.
- **Only the agent's run**: the prompt before it is sent, then a record per block. A turn that
  never starts its agent writes none.

## Threat model

- **The admins are trusted; the tracker's people are not.** An admin is whoever may write
  cluster-scoped resources or the release namespace, or an AgentWorkspace, AgentRole or
  AgentSkill: a workspace's author is an admin. The design does not guard against an admin, and
  could not: whoever may write the release namespace can delete a NetworkPolicy, swap an image
  or read a Secret. It guards against an admin's mistakes instead: the model gateway's
  NetworkPolicy is not a value, so no setting opens the gateway's admin API to the agents by
  accident. The end users are the people who talk to the operator through the tracker. The
  agent acts on their words -- its CLI calls the model gateway itself, and with a shell it may
  try anything its pod's network allows -- so it is on their side of the line, with the
  cluster's other workloads and the internet. Every guard below is against them; that an admin
  could undo one is not a security finding.
- **Runner images are the cluster admins'.** An AgentRuntime is cluster-scoped, so only who
  may write cluster-scoped resources adds one; a workspace names one of those offered. The
  operator may only `get` them.
- **Issue text is untrusted.** Every agent receives it framed as the request; only accounts the
  workspace maps to `member` or above cause anything, and only [their comments](#authority) are
  read; with the marker key, an edited agent comment stops the work instead of feeding the next
  agent words it never wrote. The issue's own title and description are the exception: they are read
  on every turn, whoever wrote them, and GitLab lets an issue's author edit them, whatever their
  role, after a plan was approved too. That is by design: nothing runs on an issue until a `member`
  labels it, and no step until an `approver` signs its plan or, with no approval command, a `member`
  starts it, so its text is theirs to check, and the README tells them. Not built, as one more gate
  behind the admin's two: holding a stranger's text to what it was when the label was put on, or
  taking an edit in only with a colleague's next act. And the agents do not receive what the tracker
  hides as a comment, which would be an instruction nobody else sees: on GitLab an HTML comment, a
  processing instruction or declaration, a link reference definition, and the rest after an unclosed
  comment. What the operator posts hides nothing, so an approval covers every word of a plan. No
  parser, either way: one of where Markdown, HTML or code begins can disagree with the tracker's,
  and each disagreement is a way to hide text -- a review found five in a first version, built on a
  CommonMark parser. So the GitLab driver strips each of them wherever one could be, code included
  -- to the agents, an issue about `<!--` loses what follows it -- and escapes every tag the
  operator posts. Where it cannot be sure GitLab's HTML ends a construct, it takes the rest of the
  text: a second review, run through GitLab's own renderer, found five more ways past, each a
  construct running on past where the filter saw it end -- a `-->` after the quote holding its
  comment had closed is text, which ends nothing. Not covered: raw HTML elements, the text inside a
  tag, links' targets and references' labels, what diagrams and formulas do not draw, Unicode (#45).
- **The agent's pod is the agent's.** It holds its issue's model key and the token the broker takes,
  both of which the agent can read too: the runner and its agent are one user. Neither is worth
  stealing: the key is good at the model gateway alone, for the issue's models, within the issue's
  budget, and only while its conversation is open; the token at the broker alone. With them, the
  agent can do within its own turn what the runner does -- call the model, fetch the repository,
  push and force-push the conversation's branch, fetch a listed host's page, write its turn's
  report, comment included -- and nothing else: no other branch, conversation or field, and nothing
  once the turn is over. What a push then sets off at the code host is another matter (below). What
  its report says it pushed is not taken from it: the broker records the pushes it relays, and the
  operator states only those. The code host's and the tracker's tokens and the signing key are not
  in the pod: the broker clones and pushes, and the operator reads the issue for the turn and posts
  its comment. The repository's own `.claude/settings.json` may be loaded by the agent's CLI, and a
  turn can leave anything on the volume for the next (#30). Its audit records are its own account as
  well: an agent allowed a shell can write lines to the container's stdout that look like them, and
  nothing in the pod can sign them with a key the agent cannot read.
- **The runner's image holds its own code and `common` alone**
  ([four apps](#four-apps-three-shared-parts)): no tracker driver, no API server client, no other
  app's code for its agent to read or run.
- **The operator** reads the Secrets a workspace names: the tracker's and the code host's tokens,
  the webhook's signing token, and the key it signs comments with. Its ClusterRole is wider than its
  work: workspaces, roles and skills work in the release namespace alone (#14), and it may read any
  Secret by its name, and create and delete Jobs and volumes, in the whole cluster. A Job runs as
  any ServiceAccount of its namespace, so whoever took its pod over could take the cluster over.
  Narrowing that changes how the operator is installed, so it comes with the next major release
  (#91).
- **The broker** holds a workspace's code-host token for each request it forwards, and may read
  the release namespace's Secrets, as the receiver may (#2). Whoever may create pods there can run
  as any of its ServiceAccounts, the broker's included: the namespace is the boundary.
- **The model gateway** holds the LLM provider's key and every open issue's key's hash, and is
  reached by runner pods on 4000 and the operator on 15000 alone. What any key may ask it is
  narrowed by the request rule -- the Messages API alone, at standard prices, without MCP servers or
  server tools but web search -- for the gateway otherwise passes a request that names a model on to
  any of the provider's paths with the provider's key. Its admin API -- UI, configuration, log
  levels, request traces, shutdown -- answers whoever reaches it, and only its NetworkPolicy, which
  no value turns off, keeps every pod but the operator's out: on a CNI that does not enforce
  NetworkPolicy, a runner's pod may shut the gateway down, and on any CNI a host-network pod or a
  process on the gateway's node may. Whoever may create pods in the release namespace may label one
  as the operator's, and whoever may write NetworkPolicies there may open the port; whoever may read
  its Secrets may read the provider's key and every issue's key there: the namespace is the
  boundary, as for the broker -- and the gateway's node.
- **The network policies** let runner pods reach the model gateway and the broker, and nothing
  else -- no DNS, no address, no other pod -- and let nothing reach a runner; the gateway is
  reached by runners and the operator alone, and reaches DNS and TCP 443 at Anthropic's API's
  addresses, whatever the values say; the broker is reached by runner pods alone, and reaches
  DNS, the API server and TCP 443 on public addresses -- the code host, the AgentSkills'
  repositories and the listed fetch hosts. The confinement needs a CNI that enforces
  NetworkPolicy; the secrets do not depend on it.
- **Trusted inputs**: AgentRoles (prompts and options -- `Bash` in a role is a shell for whoever
  writes the issue, #1), AgentSkills, and the flow, which decides who may spend. Who can change
  them is a boundary like RBAC. So is who can write an AgentWorkspace: it names which Secret of
  its namespace the operator sends to which host -- the tracker token to the tracker's
  `baseUrl` as soon as the workspace is checked, the code host's on a turn.
- **A push runs the project's CI**, and guarding that is the job of the project's owner on the code
  host, not the operator's. The pod's network is closed, the pipeline's is not: a push starts the
  pipeline its branch holds, which the agent may have written, before anyone has looked at it, on
  the project's runners, with the CI variables an unprotected branch gets and a job token that acts
  for the code host token's account. Whoever may push a branch has that reach; the agent, which acts
  on the words of the tracker's people, has it too. One guard covers both, and only the project can
  set it: variables and runners marked protected (README.md#your-projects-ci). A pipeline file kept
  in another project is not enough by itself: its jobs still run the code on the branch. The
  operator holds no pipeline back: that would guard against the agents alone, and leave their work
  unchecked until a person let the pipeline run.
- **The receiver** is the only public component, and never calls the tracker. Until a webhook's
  signature has been checked anyone may be asking, so by then it has read no body over 25 MiB, the
  most GitLab or GitHub sends; has given one answer for every workspace that takes no webhook, its
  log alone saying why; and nowhere describes its API. Without that limit one request filled the
  pod's memory. Several large ones at once still do (#2): a bound on those must not refuse a webhook
  that is signed, for the tracker does not send it again (#72). Nor may one webhook hold up the
  rest: what waits for the API server waits on a thread, and the probes need none. It uses the
  webhook secret alone, but its Role may read every Secret in the release namespace (#2), so whoever
  takes the receiver over has the tokens there.
- **What the operator posts** runs nothing on the tracker, and no label or approval done
  with its tracker token stands; whoever holds that token can still act on the tracker as
  its account. What the broker pushes asks the code host for nothing but the push.

## Build and release

Everything builds and tests in containers, with Task. CI runs lint, types, the tests, the
policy's tests and helm lint; the release workflow runs that same gate before it builds anything,
then the images, the chart (to `oci://ghcr.io/agentic-operator/charts`; a fork's release, to its
own owner's) and the release notes.

### Names

The API group, and every label, annotation and path of ours, is under
`agentic-operator.github.io`: it comes with the organisation on GitHub and stays ours while the
organisation exists. A domain would have to be bought, and renewed for as long as any cluster runs
this: whoever took it over would own the group's name, and the address every agent commits as,
`agent@` it. No mail reaches this one.

A runner, its image and its AgentRuntime's `agent` are named for the SDK that runs the turn:
`runner-claude-agent`, `claude-agent`. Not for Claude Code, which that SDK runs: Anthropic lets
others call what they build "Claude Agent", and not "Claude Code"
(code.claude.com/docs/en/agent-sdk/overview, branding guidelines, read 2026-12-21). Text may still
say that Claude Code runs there, because it does.

### License and notices

The code is under the Apache License 2.0, and the copyright is the maintainer's, by name, in
LICENSE and in NOTICE, which whoever passes the code on must keep. Every place that names an owner
-- the seven distributions, the chart, the README -- names the same one, and none gives an
address: metadata is copied to where nobody can take it back from (`tests/test_notices.py`).

An image passes on the work of others too, so each holds three files in `/licenses`: LICENSE,
NOTICE, and THIRD_PARTY_NOTICES, which says what of others' is in the image, under which license,
and where. One text serves all four, in sections by image: four would be four to keep true. The
files are at the repository's root and reach the builds through a bake target that holds those
three alone, since no image's build may see the whole tree. They are plain text, for no image
holds Markdown. The chart holds LICENSE and NOTICE alone: nothing in it is anyone else's, and the
cluster pulls OPA and agentgateway from their makers.

- **Claude Code is not open source**, though the SDK that holds it calls itself MIT. Anthropic
  lets a product ship it on conditions (code.claude.com/docs/en/legal-and-compliance, read
  2026-12-28): it stays as Anthropic publishes it, no way to sign in is taken out, and nobody pays
  for or resells its users' Claude -- here everyone brings a key of their own.
- **The GPL asks for source code too.** git is under version 2 alone, whose section 3 wants the
  source code in the same place as the program, or a written offer good for three years. A
  registry has no place for source code beside an image, so the notice makes the offer, in the
  maintainer's name. It also points to snapshot.debian.org, which keeps every version Debian
  published, so that nobody needs to ask.

Check 4 holds every image to this. It fails when one of the three files is not the repository's,
when the image lacks a path the notice names for it, when the notice does not name a Python package
whose license asks for more than its own text, or an archive of packages, such as the copy of pip
Python carries, and when Claude Code is not what its publisher's hash says.

### Four apps, three shared parts

Each app is a top-level directory with its own Dockerfile, built into an image of its own:
`operator/`, `receiver/`, `broker/` and `runner-claude-agent/`. OPA and agentgateway, which the
chart runs too, come from their makers: we build neither. A runner is named for the agent it
drives, `runner-<agent>`, as an AgentRuntime's `agent` names it: each new agent brings a runner of
its own, so an admin reading `agent: claude-agent` knows which image to build `FROM`. What two or
more apps use lives in `shared/`: `common` (the models two apps exchange, logging, i18n, the
version, config, cost, the gateway's and jobs' names), `kube` (the API server helpers) and
`providers` (the tracker drivers). A module one app alone uses lives in that app, so `shared/`
cannot become a place for anything. A runner, whose image runs model-written code, takes `common`
alone.

Python sees one namespace, `agentic_operator`, of which every app and part provides a piece (PEP
420): seven distributions, one version, each pinning the third-party packages it imports. An app
declares the parts it takes in `[tool.agentic] parts`, never as a dependency, so pip never asks an
index for a name of ours, where a package of the same name could stand in for it: an image
installs ours from its own build contexts. `docker-bake.hcl` declares every build -- an app's
directory and its declared parts, each a named context -- and builds the targets it is given at
the same time. Each Dockerfile names each part as an empty stage the bake file replaces, so a
build without it fails rather than fetch an image by that name.

Four checks hold the isolation, each proven by the leak it exists to catch:

1. **Builds:** each build's contexts are its directory and its declared parts, read from bake's
   own resolution (`tests/test_isolation.py`). The operator's test stage alone also takes the
   chart's decision policy and the OPA build the chart runs: the data its decisions run on.
2. **Tests:** each app's and part's tests and mypy run in its own image, which holds it and its
   declared parts alone. mypy does not ignore a missing import: a part that has lost its type
   marker fails the apps that take it, where `ignore_missing_imports` passed, having checked
   nothing across the seam.
3. **Imports:** every import, lazy ones included: no app imports another, no part imports an app,
   a distribution declares exactly the parts it needs, every shared module is reached by two apps
   at least, the runner takes `common` alone, and an app's tests import only what its image holds
   (`tests/test_isolation.py`).
4. **Images:** every file under a directory named `agentic_operator`, wherever it is in an image
   (`__pycache__` aside), by path and hash, is its app's or its parts'; the runner's image cannot
   import the Kubernetes client or python-gitlab; and no image holds Markdown but the license
   notices its packages must carry, nor pip or its cache (`docker/check-image.sh`). Nothing we
   run needs pip, and scanners report the advisories of the libraries inside it. The check holds
   the [notices](#license-and-notices) to be true, too.

A test that needs two apps -- the operator writing what the runner reads, say -- is a seam, and
stays at the top level, run in the dev image, which installs everything.

On every push the app jobs, the part jobs and the gate start together, none waiting for another.
Each app job tests and builds its app in one bake, and runs check 4 on the image; each build target
writes a scope of the Actions cache of its own. The e2e job waits for the gate and the apps, and
builds all its images at once from their cache: a read, not a second round of builds. The images do
not travel as artifacts, several hundred megabytes a run: the cache already holds them, and the
release builds from source in any case. A release builds them at once, stamps the tag into every
distribution, proves the version each image reports, and runs check 4 on what it published. A
published image carries no build record (provenance): buildx's, on GitHub Actions, embeds the push
event -- the pusher's email, the commit message, the repository's URLs -- and an image carries its
attestations wherever it goes, so a public one would publish them. The release proves none is
attached. The build action would also print that event in the job's log and upload it as an
artifact, and anyone reads both on a public repository: every workflow that builds an image turns
both off. What an agent needs to know about the operator it reads from the repository, not from an
image.

### The end-to-end suite

After the gate, CI runs the end-to-end suite (`task e2e`, `e2e/`), and so does every release
before it builds an image. It installs the chart from the tree on a throwaway k3s, with the images
the commit builds and the model gateway's pulled from its maker, by the digest the chart names,
and runs each scenario of the release plan on its own issue: what the unit tests
cannot see -- the chart, RBAC, the network policies, the broker in the path, the receiver, operator
and runner talking to each other. Two things stand in for the world, each held to what it stands
for:

- **A mocked GitLab** (`e2e/mock/gitlab`): the REST calls the product's client makes, git through
  `git http-backend`, and webhooks signed as GitLab signs them. Its tests drive it with the
  product's own client and parse its webhooks with the receiver's own code, so it cannot drift
  into answering what GitLab would not. It sits outside the cluster, as a real GitLab does, and
  the broker reaches it through the policy README.md#network documents for a private one.
- **A mocked Claude API** (`e2e/mock/model.py`): the Messages API as the pinned SDK's CLI calls it,
  recorded with `e2e/mock/probe.py`, answering each turn from a script its issue, comment or plan
  step carries. The runner, the SDK, the CLI and the model gateway are the ones that ship, the
  gateway pointed at the mock (`gateway.anthropicBaseUrl`), so a change in how the SDK ends a turn
  or reports its spend shows here. An SDK upgrade fails `tests/test_e2e_model.py` until what its
  CLI sends is recorded.

A green run means what it says. It fails, though pytest would pass it, when a scenario its profile
should run was skipped, or when a mock could not answer as the real service would: a request the
mocked model refused, or a call the mocked GitLab does not implement, which it answers 404 as GitLab
answers a route it does not have and logs as unknown. The mocked GitLab is held to GitLab where the
product could otherwise slip: notes newest first unless asked, a system note cross-linking each
issue a merge request names, a fork's merge requests listed with the project's own, tokens of their
own on each host. A turn is read once the operator has decided on it -- the next turn started, or
the conversation parked or stopped -- since it hands a merge request over before it writes that
decision; a middle turn of an automatic advance, which a later one replaces as the last within
seconds, is read from what persists of it. Each scenario's assertions are proven by a product mutant
it catches.

No image that ships holds `e2e/` (`tests/test_e2e_guard.py`). What a mock cannot show -- the model's
own behaviour, a real GitLab's pipelines -- is the live run's (`task e2e-live`, or the manual
`e2e-live` workflow): GitLab CE and a GitLab Runner in place of the mocked GitLab, the real model in
place of the mocked one. A real model follows no script, so its scenarios
(`e2e/scenarios/test_live.py`) give it work in words and assert what does not hang on its words: an
issue through its plan, approval, pushes and merge request (S1, S3, S4, S6), a pipeline per push
(S7), the real CLI stopping a turn at the cap (S11). S10, S12's kill and S13 run in both profiles,
their issue in words for the real model: past the first plan they need none, and they meet GitLab
CE's own edits, closes and reopens. Two assertions are on the model itself: its own text never
claims a push (S4), and an instruction injected into an issue is not followed (S14). The scenarios
that need an agent to act on cue are the mocked run's; each run records what it skipped as not
exercised, with why. The live run is also where a drift between the mocked GitLab and GitLab shows.
It runs `claude-haiku-5-5`, the cheapest model, under a cap on every issue, for less than 1 USD a
run. Its key goes to the cluster's Secret and nowhere else the run writes on purpose: `stack.json`
leaves it out, and the records, the JUnit report and every dump are scrubbed of it. The workflow
uploads those, never the raw compose log, which holds GitLab's own logs.

The notes are the tag's `## v<version>` section of `docs/UPGRADING.md`, cut at the next such
heading and read at the tagged commit -- so a section is written before the tag, and a fix after
it also needs `gh release edit`. Anything above the newest section is never published. A version
with a suffix (`-dev`) is published as a prerelease; any other as a release, which GitHub shows
as the latest. Pre-1.0, breaking changes ship without a deprecation window, each with the
manifest edit it needs.

### The documentation

One manual, the README, for whoever runs the operator or works with it: one page can be searched
whole, and nobody has to learn which of many files holds what. It says what the operator is, how far
along it is and what it costs before it says how to install it, and its contents go by what a reader
wants to do. This file is the maintainers'; `docs/UPGRADING.md` is each release's own.

SECURITY.md, CONTRIBUTING.md and CODE_OF_CONDUCT.md are files of their own because GitHub shows each
where it is needed. They say how to report and how to help, and leave the rest to the manual: who is
trusted, what leaves the cluster and what is not closed yet are in the README, for an admin reads
them to decide, long before anyone has a hole to report. A gap is named there with what to do about
it, not with how to use it. The code of conduct is the Contributor Covenant by reference, and reports
go through GitHub, so nothing has to follow the covenant's text or publish an address. A contribution
comes with a sign-off, the Developer Certificate of Origin, and no agreement to sign.

`tests/test_docs.py` holds the texts to the code: each example to its CRD or the chart's values,
each table to the catalog, each pointer to its heading. It also holds that what the operator is and
does is said of any tracker, code host and LLM provider: GitLab, Anthropic and Claude are named in
facts of their own, in the examples, and in the front page's one paragraph on which are ready. That
the shipped examples work, S36 holds: it runs the quick start's files, with only the fields its
reader is told to set, from a label to a merge request.

## Deliberately not built

The list is the README's [Not built](../README.md#not-built). The reasoning behind the larger
choices:

- **No SDK sessions.** A conversation continues from its volume and its thread, which a person
  can read and edit; a hidden session would be a second, unreadable record.
- **No pipeline of the agents' repository is enforced.** How that repository builds and tests
  is its owner's: the merge request shows the pipeline, and merging is a person's call.
- **No per-role skills field.** `agentOptions.skills` already narrows a role's; a field of our
  own would be a second control for one outcome.
- **No deprecation window before 1.0.** A shim for an old field would live in the new code and
  cannot fix the old CRD rejecting the new manifest; sync order is what helps.
