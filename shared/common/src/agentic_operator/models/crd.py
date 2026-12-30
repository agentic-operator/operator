"""Typed mirrors of the CRD specs and status.

CRDs use camelCase; these models expose snake_case fields with camelCase aliases, so a raw
CR dict parses via ``AgentWorkspaceSpec.model_validate(cr["spec"])`` and serializes back with
``model_dump(by_alias=True)``. ``extra="allow"`` keeps forward compatibility if the CRD grows.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class _Base(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="allow",
        protected_namespaces=(),  # we use fields named "model"
    )


# --- shared ---------------------------------------------------------------------------------


class SecretRef(_Base):
    name: str
    key: str


class Budget(_Base):
    """Per-level brakes. Turns bound how long a turn runs; money is bounded per issue.

    Token caps used to live here and were never enforced -- the Claude Agent SDK bounds a
    query in USD (``max_budget_usd``), not in tokens, and dollars are the thing worth
    bounding anyway.
    """

    max_turns: int | None = None


# --- AgentWorkspace -------------------------------------------------------------------------


class GitLabConfig(_Base):
    base_url: str = "https://gitlab.com"
    project_id: str | None = None
    token_secret_ref: SecretRef | None = None
    webhook_secret_ref: SecretRef | None = None


class GitHubConfig(_Base):
    base_url: str = "https://api.github.com"
    repo: str | None = None  # "owner/repo"
    token_secret_ref: SecretRef | None = None
    webhook_secret_ref: SecretRef | None = None


class _TrackerExtras(_Base):
    """Fields that only make sense on the tracker, never on the code host.

    The account agentic-operator posts as: its own comments must never start a turn, or the
    agent's summary would trigger the next turn indefinitely. Unset = resume disabled, because
    we cannot rule that loop out. Nothing done with it, or with the account the tracker token
    acts as, counts as a person's act.

    ``authority`` maps this tracker's own role names onto the operator's four roles. Unset uses
    the driver's conservative default (see ``policy.authority.DEFAULTS``); set, it REPLACES the
    default rather than merging, so a role left out is reported as unmapped instead of being
    silently assigned.
    """

    operator_account_identifier: str | None = None
    authority: dict[str, str] | None = None
    # What to do when the tracker will not say who triggered a turn. Refusing is the safe
    # default, but a tracker that cannot attribute an action at all would then never start any
    # work -- so a consumer on such a tracker can accept the trigger label as the authorising
    # act itself, deliberately and in writing. Never inferred from the driver: whether an
    # unattributable trigger is acceptable is policy, and policy belongs to the consumer.
    require_attributed_trigger: bool = True


class GitLabTrackerConfig(GitLabConfig, _TrackerExtras):
    pass


class GitHubTrackerConfig(GitHubConfig, _TrackerExtras):
    pass


class TrackerConfig(_Base):
    """The issue board. Source of the conversation, of identity, and of authority."""

    # The backend is inferred from whichever block is set (set exactly one).
    gitlab: GitLabTrackerConfig | None = None
    github: GitHubTrackerConfig | None = None
    jira: dict[str, Any] | None = None  # typed once a driver exists

    @property
    def driver(self) -> str | None:
        for name in ("gitlab", "github", "jira"):
            if getattr(self, name) is not None:
                return name
        return None

    @property
    def _block(self) -> _TrackerExtras | None:
        return self.gitlab or self.github

    @property
    def operator_account_identifier(self) -> str | None:
        block = self._block
        return block.operator_account_identifier if block else None

    @property
    def authority(self) -> dict[str, str] | None:
        block = self._block
        return block.authority if block else None

    @property
    def require_attributed_trigger(self) -> bool:
        block = self._block
        return block.require_attributed_trigger if block else True


class ScmConfig(_Base):
    # The backend is inferred from whichever block is set (set exactly one).
    gitlab: GitLabConfig | None = None
    github: GitHubConfig | None = None


class SeniorityModel(_Base):
    model: str
    budget: Budget = Field(default_factory=Budget)


class TriageConfig(_Base):
    """Which role plans the work.

    ``roleName`` names an AgentRole in the same namespace. It is the only role that runs while
    a conversation has no plan, and the only one whose output is a plan. Triage may staff any
    role in the namespace: there is no allow-list, because a second catalogue only has to be
    kept in step with the first. A role says when it should be involved in its own
    ``triageHints``.

    There is no ``model`` here. Triage is a role, so its model comes from the workspace's
    ``seniorityModels`` and the role's own ``modelOverrideByLevel``, exactly like every other
    role.
    """

    enabled: bool = True
    role_name: str | None = None
    # The exact comment that approves a plan, e.g. "/go". Unset means no gate: a plan runs as
    # soon as triage writes one, which is the behaviour before this existed. Who may say it is
    # not configured here -- it is whoever the tracker's authority map grades as `approver`.
    approval_command: str | None = None


class WorkflowConfig(_Base):
    """This workspace's override of the operator's workflow policy (``workflow.policy``).

    Each field overrides alone; an unset field inherits the chart's value. No defaults here on
    purpose: a default would always override the chart, and the global setting would do
    nothing.
    """

    advance: Literal["onComment", "automatic"] | None = None


class EscalationConfig(_Base):
    strategy: str = "auto"  # auto | manual


class ConversationConfig(_Base):
    storage_class_name: str | None = None
    pvc_size: str = "5Gi"
    base_branch: str = "main"
    branch_prefix: str = "agent/issue-"


class BudgetCaps(_Base):
    currency: str = "USD"
    fx_rate: float = 1.0  # target-currency units per 1 USD
    # Total spend allowed on one work item, in `currency`. Enforced by the model gateway, on
    # every call a turn makes: the one after the cap is reached is refused.
    per_issue_hard_cap: float | None = None


class SecretsConfig(_Base):
    # No Anthropic key: the model gateway holds it, named on the chart
    # (gateway.anthropicApiKeySecretRef), and a turn calls the gateway with its issue's own key.
    # Optional HMAC key that signs the comment attribution marker, making a later edit of a
    # comment we posted detectable. Read by the operator, which posts every turn's comment; never
    # in a runner's pod. Unset = markers are emitted unsigned.
    marker_signing_key_secret_ref: SecretRef | None = None


# How much of what an agent does in a turn its runner logs: nothing, each tool call and what it
# acted on, or everything the agent was given and did (runner.audit).
AuditLogsVerbosity = Literal["none", "actions", "full"]


class AgentWorkspaceSpec(_Base):
    tracker: TrackerConfig
    scm: ScmConfig
    triage: TriageConfig = Field(default_factory=TriageConfig)
    workflow: WorkflowConfig = Field(default_factory=WorkflowConfig)
    seniority_models: dict[str, SeniorityModel] = Field(default_factory=dict)
    escalation: EscalationConfig = Field(default_factory=EscalationConfig)
    conversation: ConversationConfig = Field(default_factory=ConversationConfig)
    budget: BudgetCaps = Field(default_factory=BudgetCaps)
    trigger_label: str = "ai-agent"
    secrets: SecretsConfig = Field(default_factory=SecretsConfig)
    # AgentSkills, by name in this namespace, whose skills every role's agent here can use.
    skills: list[str] = Field(default_factory=list)
    # The AgentRuntime whose image runs this workspace's turns; None: the chart's default.
    runtime_name: str | None = None
    # What each turn's runner writes to its log of what the agent did (runner.audit).
    audit_logs_verbosity: AuditLogsVerbosity = "none"

    def code_host_token_ref(self) -> SecretRef | None:
        """The Secret the code host's token is in: the code host's own, else the tracker's.

        One answer for the two that use it -- the broker, which clones and pushes for a turn,
        and the operator, which opens the merge request -- so they never act as two accounts.
        """
        scm = self.scm.gitlab or self.scm.github
        tracker = self.tracker.gitlab or self.tracker.github
        return (scm.token_secret_ref if scm else None) or (
            tracker.token_secret_ref if tracker else None)

    def branch(self, work_item_id: str) -> str:
        """The branch a work item's turns work on and push to. The broker lets a turn push this
        branch and no other, so it is worked out here from the workspace, never taken from
        anything a turn reports."""
        return f"{self.conversation.branch_prefix}{work_item_id}"


# --- AgentSkill -----------------------------------------------------------------------------


class AgentSkillSpec(_Base):
    """Skills from a git repository's ``skills/`` directory, at a tag (docs/DESIGN.md#skills)."""

    repository: str
    version: str  # a tag, fetched as named


# --- AgentRuntime ---------------------------------------------------------------------------


class AgentRuntimeSpec(_Base):
    """An image a workspace's turns can run in, offered by a cluster admin (README.md#runtimes).

    ``agent`` has one value until a second agent is built: each adds its own, with its runner
    image."""

    agent: Literal["claude-agent"]
    image: str = Field(min_length=1)


# --- AgentRole ------------------------------------------------------------------------------


class Capabilities(_Base):
    scm: str = "write"  # none | read | write
    service_account_name: str | None = None


class AgentRoleSpec(_Base):
    display_name: str
    discipline: str
    triage_hints: str | None = None
    available_levels: list[int] = Field(default_factory=lambda: [1, 2, 3])
    persona_by_level: dict[str, str] = Field(default_factory=dict)
    system_prompt_template: str
    capabilities: Capabilities = Field(default_factory=Capabilities)
    # Passed 1:1 to the Claude Agent SDK ClaudeAgentOptions (permission_mode, allowed_tools,
    # disallowed_tools, setting_sources, max_turns, ...). Not translated or validated by the
    # operator -- the admin owns keeping this safe for the cluster.
    agent_options: dict[str, Any] = Field(default_factory=dict)
    model_override_by_level: dict[str, str] = Field(default_factory=dict)
    budget_override_by_level: dict[str, Budget] = Field(default_factory=dict)
    resources: dict[str, Any] | None = None


# --- AgentConversation ----------------------------------------------------------------------


class Spend(_Base):
    input_tokens: int = 0
    output_tokens: int = 0
    # Web searches, each charged on top of tokens (operator/cost.py WEB_SEARCH_USD): the model
    # gateway cannot count them, so the turn reports them and the operator adds their fee.
    web_searches: int = 0
    # The model gateway's count, as the operator read it. None means UNKNOWN -- a runner's report,
    # which carries no amount, or a turn the gateway could not be read for -- deliberately
    # not 0.0, which would claim the turn was free.
    amount: float | None = None
    currency: str = "USD"


class PlanStep(_Base):
    role: str
    level: int
    order: int
    # What this role must accomplish in this step, written by triage. Without it a plan says
    # who works and never what on, and every step but the first is guesswork from the thread.
    objective: str | None = None
    state: str = "pending"
    job_name: str | None = None
    # No `model`: it is derived from (role, level) via seniorityModels and the role's
    # modelOverrideByLevel, so storing it here was a second copy that nothing read.
    #
    # Provider id of the comment the operator posted for this step's turn, when the provider
    # returns one. Links the control-plane record to the thread; absent for providers that do
    # not report an id.
    comment_id: str | None = None
    spend: Spend = Field(default_factory=Spend)


class WorkItemRef(_Base):
    id: str
    url: str | None = None
    title: str | None = None


class AgentConversationSpec(_Base):
    workspace_ref: str
    work_item: WorkItemRef
    # The account whose action last triggered this conversation from OUTSIDE the thread --
    # applying the trigger label, reopening. Comments need no such record: the thread names
    # its own author, and it wins when it does. This exists because a label leaves no trace in
    # the thread, so without it the label path has nobody to authorize. None = the tracker did
    # not say, which `tracker.<driver>.requireAttributedTrigger` decides what to do about.
    triggered_by: str | None = None


class Estimate(_Base):
    worst_case: float | None = None


class Condition(_Base):
    type: str
    status: str
    reason: str | None = None
    message: str | None = None
    last_transition_time: str | None = None


class WaitingFor(_Base):
    """Who must act next, and why. Absent means nothing resumes this conversation.

    ``reason`` distinguishes situations that are the same to the operator -- nothing running,
    a person's move -- but very different to the person: TurnComplete (review what the agent
    did), TurnCapReached, BudgetExhausted (raise the cap or narrow the issue).
    """

    kind: str  # human | role
    name: str | None = None
    reason: str | None = None


class Transition(_Base):
    """The decision that last moved a conversation: which rule of the flow, on what, from where
    to where, when, under which revision of the policy (README.md#status)."""

    name: str
    event: str
    from_: str = Field(alias="from")
    to: str
    at: str
    policy: str | None = None


class SkillRecord(_Base):
    """An AgentSkill a turn installed for its agent: what the agent had, even if the tag moves."""

    name: str
    version: str
    commit: str  # what the tag resolved to when it was fetched


# The catalog's turn outcomes a runner reports, by what its turn was for: every one that occurs
# there but runner-lost, which only the operator says. The broker refuses a report with any
# other: no rule answers it, so the conversation would say it is running for good.
# tests/test_broker_report.py holds these to the catalog, and tests/test_runner.py the runner.
_ANY_TURN = frozenset({"turn-cap-reached", "budget-exhausted", "turn-errored"})
PLANNING_OUTCOMES = _ANY_TURN | {"plan-written", "questions-asked", "plan-rejected"}
STEP_OUTCOMES = _ANY_TURN | {"reported-done", "reported-blocked", "reported-nothing"}


class TurnReport(_Base):
    """What a turn's runner reports, and all it writes on the conversation.

    ``outcome`` is the catalog's word for what the turn produced (``plan-written``,
    ``reported-done``, ...). Deciding what that means is the policy's; the operator folds the
    rest -- spend, the plan, the comment's id -- into the status when it does.
    """

    turn: int
    step: int | None = None
    outcome: str
    detail: str | None = None
    # Why a plan was rejected, for the next planning turn and the person reading.
    reasons: list[str] = Field(default_factory=list)
    plan: list[PlanStep] | None = None  # the plan a planning turn wrote, when it wrote one
    complexity: int | None = None
    spend: Spend = Field(default_factory=Spend)
    # What the turn has to say on the issue. The operator posts it, signed, then clears it and
    # records the comment's id: a report with text here has not been posted yet.
    comment: str | None = None
    # The comment the operator posted from this report -- or, from a runner older than that, the
    # one the runner posted itself.
    comment_id: str | None = None
    # Whether this turn's push moved the conversation's branch on the code host. The broker's
    # to say, from the pushes it relayed (``status.lastPush``), never the runner's.
    pushed: bool = False
    # The first line of each commit this turn added to the branch, oldest first; none when it
    # pushed nothing.
    commits: list[str] = Field(default_factory=list)
    branch: str | None = None
    # The AgentSkills the turn installed for its agent: name, version, and the commit its tag
    # resolved to.
    skills: list[SkillRecord] = Field(default_factory=list)


class LastPush(_Base):
    """The last push the broker relayed to the code host for the conversation's branch, and the
    code host accepted: the turn whose pod sent it, and the commit the branch is at since."""

    turn: int
    commit: str


class AgentConversationStatus(_Base):
    # Where the conversation is: a state of the policy's catalog (README.md#states), written only
    # by the operator, from the policy's answer. Absent until its first decision: it is new.
    state: str | None = None
    last_transition: Transition | None = None
    last_turn: TurnReport | None = None
    # The broker's, as lastTurn is: what it saw a turn push.
    last_push: LastPush | None = None
    phase: str = "Pending"
    # The account whose comment approved the current plan, once the runner has matched the
    # command AND resolved that account as an approver. The operator routes on its presence:
    # it cannot make this decision itself, because resolving a role needs the tracker token.
    # Cleared whenever a new plan is written, so consent never carries across a rewrite.
    plan_approved_by: str | None = None
    message: str | None = None
    pvc_name: str | None = None
    branch: str | None = None
    merge_request_url: str | None = None
    # The commit the issue was last told its merge request shows: a plan that completes again
    # announces it again only once a turn's push has moved the branch past it.
    merge_request_commit: str | None = None
    complexity: int | None = None
    estimate: Estimate = Field(default_factory=Estimate)
    plan: list[PlanStep] = Field(default_factory=list)
    spend: Spend = Field(default_factory=Spend)
    conditions: list[Condition] = Field(default_factory=list)
    waiting_for: WaitingFor | None = None
    # Increments per turn. Job names carry it, so turn N+1 cannot collide with the finished
    # Job of turn N (whose name would otherwise be identical and silently not re-created).
    turn: int = 0
    # metadata.generation this status was produced from, and the operator build that produced
    # it. Without them a stale status is indistinguishable from a current one, and during a
    # rolling upgrade there is no way to tell which objects the new binary has touched.
    observed_generation: int | None = None
    operator_version: str | None = None
