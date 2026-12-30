"""Workspace configuration checks, reported as status conditions.

Every problem here used to be invisible. A workspace with no
``operatorAccountIdentifier`` looked healthy in ``kubectl get``, in ``kubectl describe`` and in
ArgoCD, and simply never resumed a conversation -- the only trace was one INFO line in the
*receiver* pod, emitted per inbound comment, which you had to already suspect to go looking
for. A missing Secret was worse: nothing noticed until a runner Job crashed.

Nobody tails operator logs in a GitOps setup. Conditions and Events are what ``kubectl
describe`` and ArgoCD surface, so that is where a misconfiguration has to appear.

Pure by design: the cluster lookups are injected, so the rules are testable without an API
server and the operator is left with only the wiring.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from jinja2 import meta
from jinja2.exceptions import TemplateSyntaxError
from jinja2.sandbox import SandboxedEnvironment

from agentic_operator.kube import SecretAccessDenied
from agentic_operator.models.crd import AgentWorkspaceSpec, Condition, SecretRef
from agentic_operator.operator import agent_options

# (secret name, key) -> whether it resolves
SecretProbe = Callable[[str, str], bool]
# role name -> whether an AgentRole of that name exists
RoleProbe = Callable[[str], bool]
# AgentSkill name -> whether an AgentSkill of that name exists
SkillProbe = Callable[[str], bool]
# AgentRuntime name -> whether an AgentRuntime of that name exists (cluster-scoped)
RuntimeProbe = Callable[[str], bool]
# role name -> its systemPromptTemplate, or None if the role is not there
TemplateProbe = Callable[[str], str | None]
# every AgentRole in the namespace -> its agentOptions
OptionsProbe = Callable[[], dict[str, dict[str, object]]]
# -> the account the tracker token acts as, None when the tracker does not say; raises
# TokenUnreadable when the token cannot be read, and whatever the tracker raises when it cannot
# be asked
AccountProbe = Callable[[], str | None]


class TokenUnreadable(Exception):
    """The tracker token's Secret could not be read."""


# Parsing only -- never rendering. Matches the runner's environment so a template that parses
# here parses there.
_ENV = SandboxedEnvironment()


# Conditions that say something worth knowing without stopping any work: a setting that changes
# nothing still lets the workspace run. Failing Ready for one cries wolf.
_ADVISORY = frozenset({"PolicyReadsSettings"})


def _condition(type_: str, ok: bool | None, reason: str, message: str) -> Condition:
    """``ok`` None: whether it holds is unknown -- the check could not be made."""
    return Condition(
        type=type_,
        status="Unknown" if ok is None else "True" if ok else "False",
        reason=reason,
        message=message,
        last_transition_time=datetime.now(timezone.utc).isoformat(),
    )


def _refs(ws: AgentWorkspaceSpec) -> dict[str, SecretRef]:
    """Every Secret this workspace needs, keyed by the field that asks for it."""
    # No model key: the model gateway holds the Anthropic key, named on the chart.
    out: dict[str, SecretRef] = {}
    if ws.secrets.marker_signing_key_secret_ref:
        out["secrets.markerSigningKeySecretRef"] = ws.secrets.marker_signing_key_secret_ref
    for label, block in (("tracker", ws.tracker.gitlab or ws.tracker.github),
                         ("scm", ws.scm.gitlab or ws.scm.github)):
        if block is None:
            continue
        if block.token_secret_ref:
            out[f"{label}.tokenSecretRef"] = block.token_secret_ref
        webhook = getattr(block, "webhook_secret_ref", None)
        if webhook is not None:
            out[f"{label}.webhookSecretRef"] = webhook
    return out


def _planner_sees_roles(triage_role: str, role_template: TemplateProbe) -> Condition:
    """Whether the planning role's template is actually given the role catalogue.

    The runner passes ``Roles`` on a planning turn, and a template that never mentions it
    renders perfectly and runs perfectly -- so a planner written without it looks healthy
    until the first issue it must staff someone for, where it can only guess role names out
    of the issue text. A guess fails plan validation and surfaces as PlanRejected, which reads
    as the operator refusing a reasonable plan. The cause is invisible in status, in the
    thread and in the logs, so it has to be caught here instead.
    """
    template = role_template(triage_role)
    if template is None:
        # The role's absence is already reported by RolesResolvable; do not say it twice.
        return _condition(
            "PlannerSeesRoles", True, "RoleNotReadable",
            f"the triage role {triage_role!r} could not be read, so its template was not "
            f"checked",
        )
    try:
        referenced = meta.find_undeclared_variables(_ENV.parse(template))
    except TemplateSyntaxError as exc:
        return _condition(
            "PlannerSeesRoles", False, "TemplateInvalid",
            f"the triage role {triage_role!r} has a systemPromptTemplate Jinja cannot "
            f"parse: {exc}",
        )
    ok = "Roles" in referenced
    return _condition(
        "PlannerSeesRoles", ok,
        "CatalogueRendered" if ok else "CatalogueNotRendered",
        f"the triage role {triage_role!r} renders the role catalogue" if ok else
        f"the triage role {triage_role!r} never references {{{{ Roles }}}} in its "
        f"systemPromptTemplate, so the planner is not told which roles exist and can only "
        f"guess role names from the issue text. Iterate it -- "
        f"deploy/examples/agentrole-triage.yaml has the loop.",
    )


def _options_usable(by_role: dict[str, dict[str, object]]) -> Condition:
    """Whether every role's agentOptions would survive contact with the SDK.

    Checked here because the alternative is finding out from a crashed Job: the options go
    into a dataclass constructor, so an unrecognised key raises before the agent starts, and
    the message naming it is in a log deleted an hour later.

    Every role in the namespace is checked, not just the triage role, because triage may staff
    any of them -- a typo on the engineer is this workspace's problem the first time a plan
    reaches it.
    """
    faults: list[str] = []
    fatal_roles: list[str] = []
    for role in sorted(by_role):
        found = agent_options.problems(by_role[role] or {})
        if found:
            faults += [f"{role}: {f}" for f in found]
        if agent_options.fatal(by_role[role] or {}):
            fatal_roles.append(role)

    if not faults:
        return _condition(
            "AgentOptionsValid", True, "OptionsAccepted",
            "every role's agentOptions is one the runner can start with",
        )
    return _condition(
        "AgentOptionsValid", not fatal_roles,
        "OptionRejected" if fatal_roles else "OptionIgnored",
        (f"agentOptions would stop the turn for: {', '.join(fatal_roles)}. " if fatal_roles
         else "agentOptions contains settings that will be ignored. ")
        + "; ".join(faults),
    )


def _because(error: BaseException | None) -> str:
    """`` (<type>, HTTP <status>)`` for ``error``, never its text; empty for none."""
    if error is None:
        return ""
    code = getattr(error, "response_code", None) or getattr(error, "status", None)
    return f" ({type(error).__name__}{f', HTTP {code}' if isinstance(code, int) else ''})"


def _account_matches(ws: AgentWorkspaceSpec, named: str, token_account: AccountProbe) -> Condition:
    """Whether the account the workspace names as the operator's own is the one its tracker
    token acts as -- every comment the operator posts is that account's.

    Nothing else compares them, and a wrong id is silent: the receiver skips the named
    account's comments, so a person whose id it is is never heard; a label that account applies
    starts nothing; and an approval is looked for after the operator's last comment, found
    by that id, so while that account has not commented no approval is seen.

    What an error says is not repeated: its text can carry the tracker's URL, and a URL its
    credentials. Its type and HTTP status say enough.
    """
    driver = ws.tracker.driver
    field = f"tracker.{driver}.operatorAccountIdentifier"
    if "tracker.tokenSecretRef" not in _refs(ws):
        # Asked with no token, the tracker answers 401 and would be blamed for it.
        why = f"the workspace names no tracker token (tracker.{driver}.tokenSecretRef)"
    else:
        try:
            account = token_account()
        except TokenUnreadable as exc:
            why = f"the tracker token could not be read from its Secret{_because(exc.__cause__)}"
        except Exception as exc:
            why = f"the tracker could not be asked{_because(exc)}"
        else:
            if account is None:
                why = "the tracker does not say which account its token acts as"
            else:
                ok = account == named
                return _condition(
                    "OperatorAccountMatchesToken", ok,
                    "OperatorAccountMatches" if ok else "OperatorAccountMismatch",
                    f'{field} is "{named}", the account the tracker token acts as' if ok else
                    f'{field} is "{named}", but the tracker token acts as account "{account}": '
                    f'set it to "{account}". Until then comments by "{named}" are never heard, '
                    f"a label it applies starts nothing, and an approval may go unseen.",
                )
    return _condition(
        "OperatorAccountMatchesToken", None, "TokenAccountUnknown",
        f'whether {field} "{named}" is the account the tracker token acts as is unknown: {why}',
    )


def _runtime_resolvable(ws: AgentWorkspaceSpec, runtime_exists: RuntimeProbe,
                        default_runtime: str) -> Condition:
    """Whether the AgentRuntime the workspace's turns run in exists (README.md#runtimes). A
    turn with no image to run in is not started, so a missing runtime fails Ready. English,
    as every condition is: read by whoever runs the cluster, and matched by tooling (#18)."""
    name = ws.runtime_name or default_runtime
    if runtime_exists(name):
        return _condition("RuntimeResolvable", True, "RuntimePresent",
                          f"the AgentRuntime {name!r} exists")
    if ws.runtime_name:
        message = (f"spec.runtimeName is {name!r}, but no AgentRuntime has that name, so no turn "
                   f"would start: ask a cluster admin to create it (README.md#runtimes)")
    else:
        message = (f"no runtimeName is set, and the chart's AgentRuntime {name!r} is missing, so "
                   f"no turn would start: upgrade or reinstall the chart to restore it")
    return _condition("RuntimeResolvable", False, "RuntimeMissing", message)


def evaluate(
    ws: AgentWorkspaceSpec,
    *,
    secret_exists: SecretProbe,
    role_exists: RoleProbe,
    role_template: TemplateProbe | None = None,
    skill_exists: SkillProbe | None = None,
    role_options: OptionsProbe | None = None,
    facts_read: Callable[[], set[str]] | None = None,
    token_account: AccountProbe | None = None,
    runtime_exists: RuntimeProbe | None = None,
    default_runtime: str = "claude-agent",
) -> list[Condition]:
    """Check a workspace and describe what is wrong, in the order it will bite.

    ``facts_read`` is what the decision policy's flow tests (README.md#moving-on-by-itself): a
    workflow setting the flow never reads changes nothing, and is said so here rather than left
    looking effective.
    """
    conditions: list[Condition] = []
    if facts_read is not None and ws.workflow.advance is not None:
        read = "advance" in facts_read()
        conditions.append(_condition(
            "PolicyReadsSettings", read,
            "SettingsRead" if read else "SettingIgnored",
            "the decision policy's flow reads spec.workflow.advance" if read else
            "spec.workflow.advance is set, but the decision policy's flow never reads advance, "
            "so it changes nothing here (README.md#moving-on-by-itself)",
        ))

    missing: list[str] = []
    denied: str | None = None
    for field, ref in sorted(_refs(ws).items()):
        try:
            if not secret_exists(ref.name, ref.key):
                missing.append(f"{field} -> {ref.name}/{ref.key}")
        except SecretAccessDenied as exc:
            # Stop at the first refusal. Listing every reference as "missing" when we were
            # simply not allowed to look tells the operator to create Secrets that already
            # exist -- the opposite of the truth, in the check whose whole job is to tell it.
            denied = str(exc)
            break
    if denied is not None:
        conditions.append(_condition(
            "SecretsResolvable", False, "SecretAccessDenied",
            f"cannot read Secrets in this namespace, so whether the referenced ones exist is "
            f"unknown ({denied}). This is an RBAC problem, not a missing Secret: grant the "
            f"operator ServiceAccount get on secrets.",
        ))
    else:
        conditions.append(_condition(
            "SecretsResolvable", not missing,
            "AllSecretsPresent" if not missing else "SecretMissing",
            "every referenced Secret and key exists" if not missing else
            f"cannot resolve {len(missing)} secret reference(s): {'; '.join(missing)}. "
            f"Create them (the chart deliberately does not) before a turn runs.",
        ))

    # Only the triage role has to exist up front. The roles it staffs are chosen per issue out
    # of whatever the namespace holds, so there is no list here to check -- a plan naming a
    # role that does not exist is rejected when the plan is ingested, with the reason told
    # back to triage.
    triage_role = ws.triage.role_name
    if not triage_role:
        conditions.append(_condition(
            "RolesResolvable", False, "NoTriageRole",
            "triage.roleName is not set, so nothing can plan the work and no conversation "
            "will ever get past an empty plan",
        ))
    elif not role_exists(triage_role):
        conditions.append(_condition(
            "RolesResolvable", False, "RoleMissing",
            f"triage.roleName is {triage_role!r} but no AgentRole in this namespace has "
            f"that name",
        ))
    else:
        conditions.append(_condition(
            "RolesResolvable", True, "AllRolesPresent",
            f"the triage role {triage_role!r} exists",
        ))

    # Only when the workspace lists skills: one that lists none has nothing to resolve. A turn
    # whose skills cannot be installed does not run, so a missing AgentSkill fails Ready.
    if ws.skills and skill_exists is not None:
        absent = [name for name in ws.skills if not skill_exists(name)]
        conditions.append(_condition(
            "SkillsResolvable", not absent,
            "SkillMissing" if absent else "AllSkillsPresent",
            f"no AgentSkill in this namespace is named {', '.join(repr(n) for n in absent)}, "
            f"so a turn would not run until it exists" if absent else
            "every AgentSkill the workspace lists exists",
        ))

    if runtime_exists is not None:
        conditions.append(_runtime_resolvable(ws, runtime_exists, default_runtime))

    if triage_role and role_template is not None:
        conditions.append(_planner_sees_roles(triage_role, role_template))

    if role_options is not None:
        conditions.append(_options_usable(role_options()))

    has_id = bool(ws.tracker.operator_account_identifier)
    conditions.append(_condition(
        "ResumeEnabled", has_id,
        "OperatorAccountIdentifierSet" if has_id else "OperatorAccountIdentifierUnset",
        "comments can continue a conversation" if has_id else
        "tracker.<driver>.operatorAccountIdentifier is unset, so a comment can never continue "
        "a conversation: without knowing which account is ours we cannot tell the agent's own "
        "summary from a person's, and resuming on our own comment would loop.",
    ))
    # Only when one is named: unset is ResumeEnabled's to say, and there is nothing to compare.
    if has_id and token_account is not None:
        named = str(ws.tracker.operator_account_identifier)
        conditions.append(_account_matches(ws, named, token_account))

    failed = [c for c in conditions if c.status != "True" and c.type not in _ADVISORY]
    ok = not failed
    conditions.append(_condition(
        "Ready", ok, "ConfigurationValid" if ok else "ConfigurationIncomplete",
        "this workspace can run work" if ok else
        f"{len(failed)} check(s) failed; see the other conditions",
    ))
    return conditions
