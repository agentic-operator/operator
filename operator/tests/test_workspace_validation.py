"""Misconfiguration has to be visible where an operator actually looks.

Every case here was previously silent: the workspace showed as healthy and did nothing.
"""

import socket
import threading
from contextlib import contextmanager

import pytest

from agentic_operator import kube
from agentic_operator.models.crd import AgentWorkspaceSpec
from agentic_operator.operator import validate

BASE = {
    "tracker": {
        "gitlab": {
            "projectId": "1",
            "tokenSecretRef": {"name": "t", "key": "token"},
            "webhookSecretRef": {"name": "w", "key": "secret"},
            "operatorAccountIdentifier": "4471",
        }
    },
    "scm": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "p", "key": "token"}}},
    "secrets": {},
    "triage": {"roleName": "triage"},
}


def _ws(**overrides):
    spec = {**BASE, **overrides}
    return AgentWorkspaceSpec.model_validate(spec)


def _evaluate(ws, secrets=lambda n, k: True, roles=lambda r: True, skills=lambda s: True):
    return {c.type: c for c in validate.evaluate(
        ws, secret_exists=secrets, role_exists=roles, skill_exists=skills)}


class Tracker:
    """The tracker as the workspace handlers reach it: the token in each Secret, and the account
    each token acts as -- an account, None when the tracker does not say, or an error to raise.
    ``asked`` is each token the tracker was asked about, ``bounds`` how long it had to answer."""

    def __init__(self) -> None:
        self.tokens = {("t", "token"): "glpat-agentic"}  # BASE's tracker tokenSecretRef
        self.accounts: dict[str, str | None | Exception] = {"glpat-agentic": "4471"}
        self.asked: list[str] = []
        self.bounds: list[float | None] = []

    def secret_value(self, namespace: str, name: str, key: str) -> str:
        return self.tokens[(name, key)]

    def provider(self, ws, token: str, timeout: float | None = None):
        tracker = self

        class Driver:
            def self_identity(self):
                tracker.asked.append(token)
                tracker.bounds.append(timeout)
                answer = tracker.accounts[token]
                if isinstance(answer, Exception):
                    raise answer
                return answer

        return Driver()


class Runtimes:
    """The cluster's AgentRuntimes, as the workspace check asks after them by name."""

    def __init__(self) -> None:
        self.names = {"claude-agent"}  # the chart's
        self.asked: list[tuple[str, str]] = []

    def exists(self, plural: str, name: str) -> bool:
        self.asked.append((plural, name))
        return name in self.names


@pytest.fixture(autouse=True)
def runtimes(monkeypatch) -> Runtimes:
    """Every handler here asks whether the workspace's runtime exists: by default the chart's
    runtime does, and no other."""
    from agentic_operator.operator import main as op

    cluster = Runtimes()
    monkeypatch.setattr(op.kube, "cluster_cr_exists", cluster.exists)
    return cluster


@pytest.fixture(autouse=True)
def tracker(monkeypatch) -> Tracker:
    """Every handler here asks the tracker whose its token is: by default it is the
    account BASE names."""
    from agentic_operator.operator import main as op

    world = Tracker()
    monkeypatch.setattr(op, "_TOKEN_ACCOUNTS", {})
    monkeypatch.setattr(op.kube, "secret_value", world.secret_value)
    monkeypatch.setattr(op, "tracker_provider", world.provider)
    return world


def test_a_fully_configured_workspace_is_ready():
    conditions = _evaluate(_ws())
    assert conditions["Ready"].status == "True"
    assert all(c.status == "True" for c in conditions.values())


def test_an_unset_operator_account_identifier_is_reported():
    """This was the real case: weeks of a workspace that looked fine and never resumed."""
    tracker = {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "token"}}}
    conditions = _evaluate(_ws(tracker=tracker))
    resume = conditions["ResumeEnabled"]
    assert resume.status == "False"
    assert resume.reason == "OperatorAccountIdentifierUnset"
    assert "never continue a conversation" in (resume.message or "")
    assert conditions["Ready"].status == "False"


def test_a_missing_secret_names_the_field_and_the_secret():
    """"Something is missing" is not actionable; which field wanted which key is."""
    conditions = _evaluate(_ws(), secrets=lambda n, k: n != "w")
    secrets = conditions["SecretsResolvable"]
    assert secrets.status == "False" and secrets.reason == "SecretMissing"
    assert "tracker.webhookSecretRef" in (secrets.message or "")
    assert "w/secret" in (secrets.message or "")


def test_validation_no_longer_asks_for_a_model_key():
    """Release 3: the Anthropic key is the model gateway's, set on the chart
    (gateway.anthropicApiKeySecretRef). A workspace names no model key, and none is checked."""
    ws = _ws(secrets={})
    assert not any("anthropic" in field.lower() for field in validate._refs(ws))
    assert _evaluate(ws)["SecretsResolvable"].status == "True"


def test_a_secret_that_exists_without_the_key_is_still_missing():
    """A Secret with the wrong key name fails at runtime exactly like an absent one."""
    conditions = _evaluate(_ws(), secrets=lambda n, k: k != "token")
    assert conditions["SecretsResolvable"].status == "False"


def test_the_optional_marker_key_is_only_required_when_referenced():
    assert _evaluate(_ws())["SecretsResolvable"].status == "True"
    with_marker = _ws(secrets={**BASE["secrets"],
                               "markerSigningKeySecretRef": {"name": "m", "key": "k"}})
    assert _evaluate(with_marker, secrets=lambda n, k: n != "m")[
        "SecretsResolvable"].status == "False"


def test_a_role_that_does_not_exist_is_named():
    conditions = _evaluate(_ws(), roles=lambda r: False)
    roles = conditions["RolesResolvable"]
    assert roles.status == "False" and "triage" in (roles.message or "")


def test_no_triage_role_is_its_own_finding():
    """Unset is different from misspelt, and the fix is different too.

    Without a triage role nothing can plan, so every conversation stops at an empty plan --
    which looks like the operator ignoring the issue rather than a missing field.
    """
    conditions = _evaluate(_ws(triage={}))
    assert conditions["RolesResolvable"].reason == "NoTriageRole"


def test_ready_summarises_the_others_rather_than_checking_anything_itself():
    conditions = _evaluate(_ws(), roles=lambda r: False)
    assert conditions["Ready"].status == "False"
    assert conditions["Ready"].reason == "ConfigurationIncomplete"


def test_conditions_carry_a_transition_time():
    """Without it there is no way to tell a fresh finding from a stale one."""
    for cond in _evaluate(_ws()).values():
        assert cond.last_transition_time


# --- the handler wiring: conditions must reach the CR, and Events must fire ----------------


def test_the_handler_writes_conditions_and_raises_events(monkeypatch):
    """Pure rules are useless if nothing publishes them. This is the seam."""
    from agentic_operator.operator import main as op

    events: list[dict] = []
    monkeypatch.setattr(op.kube, "secret_has_key", lambda ns, n, k: False)
    monkeypatch.setattr(op.kube, "cr_exists", lambda plural, ns, r: True)
    monkeypatch.setattr(op.kube, "get_cr", lambda plural, ns, r: {
        "spec": {"systemPromptTemplate": "plan with {{ Roles }}"}})
    monkeypatch.setattr(op.kube, "list_cr", lambda plural, ns: [])
    monkeypatch.setattr(op.kopf, "event", lambda body, **kw: events.append(kw))

    patch = type("P", (), {"status": {}})()
    tracker = {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "token"}}}
    op.on_workspace(
        spec={**BASE, "tracker": tracker}, body={}, status={}, name="ws", namespace="ns",
        patch=patch,
    )

    types = {c["type"]: c for c in patch.status["conditions"]}
    assert patch.status["ready"] is False
    assert types["SecretsResolvable"]["status"] == "False"
    assert types["ResumeEnabled"]["reason"] == "OperatorAccountIdentifierUnset"
    reasons = {e["reason"] for e in events}
    assert {e["type"] for e in events} == {"Warning"}
    assert "SecretMissing" in reasons and "OperatorAccountIdentifierUnset" in reasons
    assert "ConfigurationIncomplete" not in reasons, "Ready is a summary, not its own event"


def test_a_healthy_workspace_raises_no_events(monkeypatch):
    """Warnings that fire on healthy objects stop being read."""
    from agentic_operator.operator import main as op

    events: list = []
    monkeypatch.setattr(op.kube, "secret_has_key", lambda ns, n, k: True)
    monkeypatch.setattr(op.kube, "cr_exists", lambda plural, ns, r: True)
    monkeypatch.setattr(op.kube, "get_cr", lambda plural, ns, r: {
        "spec": {"systemPromptTemplate": "plan with {{ Roles }}"}})
    monkeypatch.setattr(op.kube, "list_cr", lambda plural, ns: [])
    monkeypatch.setattr(op.kopf, "event", lambda body, **kw: events.append(kw))

    patch = type("P", (), {"status": {}})()
    op.on_workspace(spec=BASE, body={}, status={}, name="ws", namespace="ns", patch=patch)

    assert patch.status["ready"] is True
    assert events == []


def test_a_refused_read_is_not_reported_as_a_missing_secret():
    """403 and 404 mean opposite things to whoever reads the condition.

    Shipped in 0.3.1-dev as SecretMissing on every correctly configured cluster, telling the
    operator to create Secrets that already existed -- in the release whose stated purpose was
    making misconfiguration visible.
    """
    from agentic_operator.kube import SecretAccessDenied

    def denied(name, key):
        raise SecretAccessDenied("403 reading secret ns/agentic-app-secrets")

    cond = _evaluate(_ws(), secrets=denied)["SecretsResolvable"]
    assert cond.status == "False"
    assert cond.reason == "SecretAccessDenied"
    assert "RBAC" in (cond.message or "") and "not a missing Secret" in (cond.message or "")


def test_the_probe_separates_a_403_from_a_missing_secret(monkeypatch):
    """The distinction has to start at the API call; validate can only report what it is told."""
    import pytest
    from kubernetes.client.exceptions import ApiException

    from agentic_operator import kube

    def raiser(status):
        def _read(name, namespace):
            raise ApiException(status=status)
        return type("C", (), {"read_namespaced_secret": staticmethod(_read)})()

    monkeypatch.setattr(kube, "core", lambda: raiser(403))
    with pytest.raises(kube.SecretAccessDenied):
        kube.secret_has_key("ns", "s", "k")

    monkeypatch.setattr(kube, "core", lambda: raiser(404))
    assert kube.secret_has_key("ns", "s", "k") is False


def test_a_key_that_holds_nothing_is_a_missing_one(monkeypatch):
    """A Secret made from a variable that was not set has the key, and nothing under it. The
    workspace said every Secret exists while no turn could start and no webhook was taken."""
    from agentic_operator import kube

    data = {"empty": "", "full": "dG9rZW4="}
    secret = type("S", (), {"data": data})()
    core = type("C", (), {"read_namespaced_secret": staticmethod(lambda name, ns: secret)})()
    monkeypatch.setattr(kube, "core", lambda: core)
    assert [kube.secret_has_key("ns", "s", key) for key in ("full", "empty", "none")] == [
        True, False, False]


# --- a condition must not latch on what was true the first time ------------------------------


def _settled(status: dict) -> dict:
    """A status as it stands AFTER the current build has already written it.

    Without the stamps the object looks like it was last touched by another build, which is
    itself a reason to patch -- so a fixture that omits them cannot show "nothing changed".
    """
    from agentic_operator.common.version import __version__

    return {**status, "operatorVersion": __version__, "observedGeneration": None}


def _run(op, monkeypatch, handler, *, role: bool, status: dict, events: list,
         template: str = "plan with {{ Roles }}", roles: list | None = None,
         spec: dict | None = None, skill: bool = True, asked: list | None = None):
    def _exists(plural, ns, name):
        if asked is not None:
            asked.append((plural, ns, name))
        return skill if plural == kube.SKILLS else role

    monkeypatch.setattr(op.kube, "secret_has_key", lambda ns, n, k: True)
    monkeypatch.setattr(op.kube, "cr_exists", _exists)
    monkeypatch.setattr(op.kube, "get_cr", lambda plural, ns, r: {
        "spec": {"systemPromptTemplate": template}})
    monkeypatch.setattr(op.kube, "list_cr", lambda plural, ns: roles or [])
    monkeypatch.setattr(op.kopf, "event", lambda body, **kw: events.append(kw))
    patch = type("P", (), {"status": {}})()
    handler(spec=spec or BASE, body={}, status=status, name="ws", namespace="ns", patch=patch)
    return patch.status


def test_a_role_that_appears_later_clears_the_condition_without_anyone_touching_it(monkeypatch):
    """In a GitOps rollout the operator checked the workspace just before its AgentRole arrived,
    and the workspace sat at Ready=false until the operator was restarted.

    Roles and workspaces are separate Applications with independent sync loops, so that order
    is never guaranteed. Every condition is about an object outside the workspace, and creating
    that object does not touch the workspace -- so an event-driven check alone reports whatever
    was true the first time, forever.
    """
    from agentic_operator.operator import main as op

    events: list = []
    first = _run(op, monkeypatch, op.on_workspace, role=False, status={}, events=events)
    assert first["ready"] is False

    # The role lands. Nothing edits the workspace; only the timer fires.
    later = _run(
        op, monkeypatch, op.revalidate_workspace,
        role=True, status={"conditions": first["conditions"]}, events=events,
    )
    assert later["ready"] is True, "the workspace never recovered on its own"


def test_a_workspace_that_has_not_changed_is_left_alone(monkeypatch):
    """The timer runs every minute. Patching regardless would churn resourceVersion and
    re-emit the same Warning for every broken workspace until nobody read Events at all."""
    from agentic_operator.operator import main as op

    events: list = []
    first = _run(op, monkeypatch, op.on_workspace, role=False, status={}, events=events)
    assert events, "a newly broken workspace must say so once"

    events.clear()
    again = _run(
        op, monkeypatch, op.revalidate_workspace,
        role=False, status=_settled({"conditions": first["conditions"]}), events=events,
    )
    assert again == {}, "an unchanged workspace was patched anyway"
    assert events == [], "the same Warning was raised twice"


def test_a_workspace_that_breaks_later_says_so(monkeypatch):
    """The counterweight: silence on no-change must not become silence on a real regression."""
    from agentic_operator.operator import main as op

    events: list = []
    healthy = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=events)
    assert healthy["ready"] is True and events == []

    broken = _run(
        op, monkeypatch, op.revalidate_workspace,
        role=False, status={"conditions": healthy["conditions"]}, events=events,
    )
    assert broken["ready"] is False
    assert {e["reason"] for e in events} == {"RoleMissing"}


def test_the_revalidation_is_actually_registered_with_kopf():
    """The recovery logic being correct is not the same as anything calling it.

    The original defect lived entirely in the decorators -- the check was right and nothing
    re-ran it -- and every test called the handler directly, so none of them could see that.
    The fix had the same hole one level up: deleting @kopf.timer left the whole suite green.
    This asserts the registration itself, which is the part a direct call cannot reach.
    """
    import kopf

    from agentic_operator.operator import main as op  # noqa: F401  (registers the handlers)

    timers = list(kopf.get_default_registry()._spawning.get_all_handlers())
    on_workspaces = [
        t for t in timers
        if t.selector is not None and t.selector.any_name == kube.WORKSPACES
    ]
    assert on_workspaces, "nothing re-checks a workspace; conditions latch on the first answer"
    assert all(t.interval for t in on_workspaces), "a timer with no interval never fires"


def test_an_image_only_upgrade_refreshes_the_build_that_last_checked(monkeypatch):
    """A new build ran, revalidated a healthy workspace, and left status.operatorVersion naming
    the build before it indefinitely.

    An upgrade that changes a CRD has GitOps apply the workspace again, and that update event
    writes a full status. One that changes only the image touches no object, so the field a
    deployer reads to confirm a rollout landed kept naming the build it replaced.
    """
    from agentic_operator.common.version import __version__
    from agentic_operator.operator import main as op

    events: list = []
    settled = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=events)
    assert settled["ready"] is True

    # Same conditions, older build recorded: exactly the state an image-only upgrade leaves.
    after = _run(
        op, monkeypatch, op.revalidate_workspace, role=True, events=events,
        status={**settled, "operatorVersion": "0.0.1-previous"},
    )
    assert after["operatorVersion"] == __version__


def test_refreshing_the_stamps_does_not_re_announce_an_old_failure(monkeypatch):
    """Otherwise a broken workspace warns again on every upgrade and restart."""
    from agentic_operator.operator import main as op

    events: list = []
    broken = _run(op, monkeypatch, op.on_workspace, role=False, status={}, events=events)
    assert events, "a newly broken workspace must say so once"

    events.clear()
    after = _run(
        op, monkeypatch, op.revalidate_workspace, role=False, events=events,
        status={**broken, "operatorVersion": "0.0.1-previous"},
    )
    assert after["operatorVersion"] != "0.0.1-previous", "the stamp was not refreshed"
    assert events == [], "a failure nobody has fixed was announced again"
    assert "conditions" not in after, "unchanged conditions were rewritten with new timestamps"


# --- a planner that cannot see the catalogue ---------------------------------------------------


def _planner(template: str, *, triage: str = "triage"):
    return {
        c.type: c
        for c in validate.evaluate(
            AgentWorkspaceSpec.model_validate({**BASE, "triage": {"roleName": triage}}),
            secret_exists=lambda n, k: True,
            role_exists=lambda r: True,
            role_template=lambda r: template,
        )
    }


def test_a_triage_template_that_never_reads_the_catalogue_is_reported():
    """It renders, it runs, and the planner has no idea which roles exist.

    A triage role written before the variable was documented instructed the model to "staff
    only roles that exist" with no means of knowing what those were. Nothing failed until the
    first plan that had to name someone, and that surfaced as PlanRejected -- which reads as
    the operator refusing a reasonable plan.
    """
    c = _planner("You plan work. Staff only roles that exist.")["PlannerSeesRoles"]
    assert c.status == "False" and c.reason == "CatalogueNotRendered"
    assert "Roles" in (c.message or "") and "agentrole-triage.yaml" in (c.message or "")


def test_a_triage_template_that_iterates_the_catalogue_passes():
    c = _planner("Staff from:\n{% for r in Roles %}- {{ r.name }}\n{% endfor %}")
    assert c["PlannerSeesRoles"].status == "True"


def test_a_template_jinja_cannot_parse_is_reported_here_not_at_spend_time():
    """StrictUndefined only bites once a Job is running, which costs a pod to find out."""
    c = _planner("{% for r in Roles %}{{ r.name }}")["PlannerSeesRoles"]
    assert c.status == "False" and c.reason == "TemplateInvalid"


def test_a_missing_triage_role_is_not_reported_twice():
    """RolesResolvable already says the role is absent; saying it again buries the real one."""
    conditions = {
        c.type: c
        for c in validate.evaluate(
            AgentWorkspaceSpec.model_validate({**BASE, "triage": {"roleName": "gone"}}),
            secret_exists=lambda n, k: True,
            role_exists=lambda r: False,
            role_template=lambda r: None,
        )
    }
    assert conditions["RolesResolvable"].status == "False"
    assert conditions["PlannerSeesRoles"].status == "True"


def test_the_handler_actually_asks_the_cluster_for_the_template(monkeypatch):
    """The check being right is not the same as the operator running it.

    validate.evaluate takes the probe as an argument, so every direct-call test passes one --
    and none of them can see the handler forgetting to. Removing that one keyword from
    operator/main.py left the whole suite green.
    """
    from agentic_operator.operator import main as op

    events: list = []
    status = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=events,
                  template="a planner with no catalogue")
    types = {c["type"]: c for c in status["conditions"]}
    assert "PlannerSeesRoles" in types, "the handler never checked the planner's template"
    assert types["PlannerSeesRoles"]["status"] == "False"
    assert status["ready"] is False


def test_a_workspace_with_no_triage_role_skips_the_template_check_entirely():
    conditions = {
        c.type: c
        for c in validate.evaluate(
            AgentWorkspaceSpec.model_validate({**BASE, "triage": {}}),
            secret_exists=lambda n, k: True,
            role_exists=lambda r: True,
            role_template=lambda r: "no catalogue here",
        )
    }
    assert "PlannerSeesRoles" not in conditions


def test_a_role_whose_options_would_crash_the_turn_is_reported_before_it_runs():
    """Otherwise the first sign is a crashed Job, with the reason in a log deleted in an hour."""
    conditions = {
        c.type: c
        for c in validate.evaluate(
            AgentWorkspaceSpec.model_validate({**BASE, "triage": {"roleName": "triage"}}),
            secret_exists=lambda n, k: True,
            role_exists=lambda r: True,
            role_template=lambda r: "{{ Roles }}",
            role_options=lambda: {"engineer": {"efort": "low"}},
        )
    }
    c = conditions["AgentOptionsValid"]
    assert c.status == "False" and c.reason == "OptionRejected"
    assert "engineer" in (c.message or "") and "effort" in (c.message or "")


def test_an_ignored_option_is_reported_without_failing_the_workspace():
    """It runs fine. Failing Ready for a setting that merely does nothing cries wolf."""
    conditions = {
        c.type: c
        for c in validate.evaluate(
            AgentWorkspaceSpec.model_validate({**BASE, "triage": {"roleName": "triage"}}),
            secret_exists=lambda n, k: True,
            role_exists=lambda r: True,
            role_template=lambda r: "{{ Roles }}",
            role_options=lambda: {"engineer": {"model": "claude-opus-5"}},
        )
    }
    c = conditions["AgentOptionsValid"]
    assert c.status == "True" and c.reason == "OptionIgnored"
    assert "ignored" in (c.message or "")


def test_the_handler_actually_lists_the_roles_options(monkeypatch):
    """validate takes the probe as an argument, so no direct-call test can see it omitted."""
    from agentic_operator.operator import main as op

    events: list = []
    status = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=events,
                  roles=[{"metadata": {"name": "engineer"},
                          "spec": {"agentOptions": {"efort": "low"}}}])
    types = {c["type"]: c for c in status["conditions"]}
    assert "AgentOptionsValid" in types, "the handler never checked any role's agentOptions"
    assert types["AgentOptionsValid"]["status"] == "False"


# --- workflow settings the decision policy reads ------------------------------------------------


def _advance(read: set[str] | None, advance: str | None = "automatic"):
    spec = {**BASE, "workflow": {"advance": advance}} if advance else BASE
    return {
        c.type: c
        for c in validate.evaluate(
            AgentWorkspaceSpec.model_validate(spec),
            secret_exists=lambda n, k: True,
            role_exists=lambda r: True,
            facts_read=(lambda: read) if read is not None else None,
        )
    }


def test_a_setting_the_flow_reads_is_said_to_be_read():
    c = _advance({"advance", "plan"})["PolicyReadsSettings"]
    assert (c.status, c.reason) == ("True", "SettingsRead")


def test_a_setting_the_flow_never_reads_is_reported_without_failing_the_workspace():
    """workflow.advance under a flow that never tests advance changes nothing: said, so it does
    not look effective -- but the workspace runs fine, and failing Ready for it cries wolf."""
    conditions = _advance({"plan"})
    c = conditions["PolicyReadsSettings"]
    assert (c.status, c.reason) == ("False", "SettingIgnored")
    assert "never reads advance" in (c.message or "")
    assert conditions["Ready"].status == "True"


def test_no_setting_is_no_finding():
    assert "PolicyReadsSettings" not in _advance({"plan"}, advance=None)


def test_the_handler_asks_the_policy_what_it_reads(monkeypatch, engine):
    """validate takes the probe as an argument, so no direct-call test can see it omitted."""
    from agentic_operator.operator import main as op

    monkeypatch.setattr(op, "ENGINE", engine)
    status = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=[],
                  spec={**BASE, "workflow": {"advance": "automatic"}})
    types = {c["type"]: c for c in status["conditions"]}
    assert types["PolicyReadsSettings"]["reason"] == "SettingsRead", (
        "the handler never asked the policy which settings it reads")


# --- the AgentSkills a workspace lists ---------------------------------------------------------


def test_a_skill_the_workspace_lists_that_does_not_exist_is_named():
    conditions = _evaluate(_ws(skills=["superpowers", "house"]),
                           skills=lambda s: s == "superpowers")
    skill = conditions["SkillsResolvable"]
    assert (skill.status, skill.reason) == ("False", "SkillMissing")
    assert "'house'" in (skill.message or "")
    assert "superpowers" not in (skill.message or ""), "it named one that exists"
    assert conditions["Ready"].status == "False"


def test_a_workspace_whose_skills_all_exist_is_ready():
    conditions = _evaluate(_ws(skills=["superpowers"]))
    skill = conditions["SkillsResolvable"]
    assert (skill.status, skill.reason) == ("True", "AllSkillsPresent")
    assert conditions["Ready"].status == "True"


def test_a_workspace_without_skills_has_no_skill_condition():
    assert "SkillsResolvable" not in _evaluate(_ws())


def test_an_agentskill_created_later_makes_the_workspace_ready_and_deleting_it_does_not(
    monkeypatch,
):
    """The condition is about an object the workspace only names. Creating or deleting it does
    not touch the workspace, so only the timer sees the change -- in either direction."""
    from agentic_operator.operator import main as op

    spec = {**BASE, "skills": ["superpowers"]}
    events: list = []
    first = _run(op, monkeypatch, op.on_workspace, role=True, skill=False, status={},
                 events=events, spec=spec)
    assert first["ready"] is False

    later = _run(op, monkeypatch, op.revalidate_workspace, role=True, skill=True,
                 status={"conditions": first["conditions"]}, events=events, spec=spec)
    assert later["ready"] is True, "the workspace never recovered on its own"

    events.clear()
    gone = _run(op, monkeypatch, op.revalidate_workspace, role=True, skill=False,
                status={"conditions": later["conditions"]}, events=events, spec=spec)
    assert gone["ready"] is False
    assert {e["reason"] for e in events} == {"SkillMissing"}


def test_the_check_asks_the_cluster_for_agentskills_by_name(monkeypatch):
    from agentic_operator.operator import main as op

    asked: list = []
    _run(op, monkeypatch, op.revalidate_workspace, role=True, status={}, events=[],
         spec={**BASE, "skills": ["superpowers"]}, asked=asked)

    assert ("agentskills", "ns", "superpowers") in asked


# --- the account a workspace names is the one its token acts as ------------------------------

OTHER = "1111"  # an account a workspace may name, that its tracker token does not act as


def _naming(account: str | None) -> dict:
    """BASE, naming ``account`` as the operator's own; None names none."""
    gitlab = {k: v for k, v in BASE["tracker"]["gitlab"].items()
              if k != "operatorAccountIdentifier"}
    if account is not None:
        gitlab["operatorAccountIdentifier"] = account
    return {**BASE, "tracker": {"gitlab": gitlab}}


def _account(spec: dict, token_account):
    """The workspace's OperatorAccountMatchesToken, or None when it reports none; and Ready."""
    conditions = {c.type: c for c in validate.evaluate(
        AgentWorkspaceSpec.model_validate(spec), secret_exists=lambda n, k: True,
        role_exists=lambda r: True, token_account=token_account)}
    return conditions.get("OperatorAccountMatchesToken"), conditions["Ready"]


def test_an_account_that_is_the_tokens_is_confirmed():
    matches, ready = _account(_naming("4471"), lambda: "4471")
    assert (matches.status, matches.reason) == ("True", "OperatorAccountMatches")
    assert ready.status == "True"


def test_an_account_that_is_not_the_tokens_names_the_one_to_set():
    """Nothing compared them, and a wrong id was silent -- its account's comments never
    heard, a label it applied starting nothing, an approval unseen -- while the workspace looked
    Ready."""
    matches, ready = _account(_naming(OTHER), lambda: "4471")
    assert (matches.status, matches.reason) == ("False", "OperatorAccountMismatch")
    assert ('tracker.gitlab.operatorAccountIdentifier is "1111", but the tracker token acts as '
            'account "4471": set it to "4471"') in (matches.message or "")
    assert ready.status == "False"


def test_no_account_named_is_left_to_resume_enabled_and_asks_nothing():
    """Said once: ResumeEnabled reports it unset, and there is nothing to compare."""
    asked: list[bool] = []
    matches, _ = _account(_naming(None), lambda: asked.append(True) or "4471")
    assert matches is None and asked == []


def test_a_tracker_that_does_not_say_whose_its_token_is_leaves_it_unknown():
    matches, ready = _account(_naming("4471"), lambda: None)
    assert (matches.status, matches.reason) == ("Unknown", "TokenAccountUnknown")
    assert "the tracker does not say which account its token acts as" in (matches.message or "")
    assert ready.status == "False", "a check that could not run did not pass"


class Refused(Exception):
    response_code = 401


def test_a_tracker_that_cannot_be_asked_says_why_but_not_what_its_error_says():
    """An error's text can carry the tracker's URL, and a URL its credentials: the error's type
    and HTTP status say enough."""
    def refused():
        raise Refused("401: https://agentic:hunter2@gitlab.example/api/v4/user")

    matches, ready = _account(_naming("4471"), refused)
    assert (matches.status, matches.reason) == ("Unknown", "TokenAccountUnknown")
    assert "the tracker could not be asked (Refused, HTTP 401)" in (matches.message or "")
    assert "hunter2" not in (matches.message or "")
    assert "gitlab.example" not in (matches.message or "")
    assert ready.status == "False"


def test_a_workspace_that_names_no_tracker_token_asks_the_tracker_nothing():
    """Asked with no token, the tracker answers 401 every minute, and the condition would blame
    it for what the workspace left out."""
    spec = _naming("4471")
    del spec["tracker"]["gitlab"]["tokenSecretRef"]
    asked: list[bool] = []
    matches, _ = _account(spec, lambda: asked.append(True) or "4471")
    assert (matches.status, matches.reason) == ("Unknown", "TokenAccountUnknown")
    assert ("the workspace names no tracker token (tracker.gitlab.tokenSecretRef)"
            in (matches.message or ""))
    assert asked == []


def test_a_token_that_cannot_be_read_is_said_so():
    def unreadable():
        raise validate.TokenUnreadable

    matches, _ = _account(_naming("4471"), unreadable)
    assert (matches.status, matches.reason) == ("Unknown", "TokenAccountUnknown")
    assert "the tracker token could not be read" in (matches.message or "")


def _conditions(status: dict) -> dict:
    return {c["type"]: c for c in status["conditions"]}


def test_a_wrong_account_is_said_until_it_is_fixed(monkeypatch, tracker):
    """Through the handlers -- the token from the workspace's Secret, its account from the
    tracker -- and across a change: named wrongly, the workspace says so once and warns; fixed,
    the minute's check clears it, without asking the tracker again, since a token's account
    never changes."""
    from agentic_operator.operator import main as op

    events: list = []
    wrong = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=events,
                 spec=_naming(OTHER))
    said = _conditions(wrong)["OperatorAccountMatchesToken"]
    assert (said["status"], said["reason"]) == ("False", "OperatorAccountMismatch")
    assert 'set it to "4471"' in said["message"]
    assert wrong["ready"] is False
    assert [e["reason"] for e in events] == ["OperatorAccountMismatch"]
    assert tracker.asked == ["glpat-agentic"]

    events.clear()
    fixed = _run(op, monkeypatch, op.revalidate_workspace, role=True, events=events,
                 status={"conditions": wrong["conditions"]}, spec=_naming("4471"))
    said = _conditions(fixed)["OperatorAccountMatchesToken"]
    assert (said["status"], said["reason"]) == ("True", "OperatorAccountMatches")
    assert fixed["ready"] is True and events == []
    assert tracker.asked == ["glpat-agentic"], "a token's account was asked about again"


def test_a_mismatch_in_other_words_is_written_without_a_new_warning(monkeypatch, tracker):
    """The message is what a person acts on: the id to set. One wrong id edited to another, or
    the token swapped for another account's, leaves status and reason as they were -- written
    only when those change, the message would go on naming the fix for a state that has passed,
    under the generation it claims to have seen. A Warning is for a change of status or reason."""
    from agentic_operator.operator import main as op

    events: list = []
    first = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=events,
                 spec=_naming(OTHER))
    events.clear()

    edited = _run(op, monkeypatch, op.on_workspace, role=True, events=events,
                  status=_settled({"conditions": first["conditions"]}), spec=_naming("2222"))
    said = _conditions(edited)["OperatorAccountMatchesToken"]
    assert said["reason"] == "OperatorAccountMismatch"
    assert 'operatorAccountIdentifier is "2222"' in said["message"], said["message"]

    tracker.tokens[("t", "token")] = "glpat-someone"
    tracker.accounts["glpat-someone"] = "5000"
    rotated = _run(op, monkeypatch, op.revalidate_workspace, role=True, events=events,
                   status=_settled({"conditions": edited["conditions"]}), spec=_naming("2222"))
    said = _conditions(rotated)["OperatorAccountMatchesToken"]
    assert 'set it to "5000"' in said["message"], said["message"]
    assert events == []


def test_an_unknown_whose_cause_changes_says_the_new_cause(monkeypatch, tracker):
    from agentic_operator.operator import main as op

    tracker.accounts["glpat-agentic"] = TimeoutError()
    first = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=[],
                 spec=_naming("4471"))
    assert "(TimeoutError)" in _conditions(first)["OperatorAccountMatchesToken"]["message"]

    tracker.accounts["glpat-agentic"] = Refused()
    events: list = []
    later = _run(op, monkeypatch, op.revalidate_workspace, role=True, events=events,
                 status=_settled({"conditions": first["conditions"]}), spec=_naming("4471"))
    said = _conditions(later)["OperatorAccountMatchesToken"]["message"]
    assert "(Refused, HTTP 401)" in said, said
    assert events == []


def test_a_token_swapped_for_another_accounts_is_asked_about(monkeypatch, tracker):
    """The other change: the Secret's token, now another account's. What was learnt about the
    old token says nothing about the new one."""
    from agentic_operator.operator import main as op

    first = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=[],
                 spec=_naming("4471"))
    assert first["ready"] is True

    tracker.tokens[("t", "token")] = "glpat-someone"
    tracker.accounts["glpat-someone"] = "5000"
    events: list = []
    swapped = _run(op, monkeypatch, op.revalidate_workspace, role=True, events=events,
                   status={"conditions": first["conditions"]}, spec=_naming("4471"))
    said = _conditions(swapped)["OperatorAccountMatchesToken"]
    assert said["reason"] == "OperatorAccountMismatch" and 'set it to "5000"' in said["message"]
    assert [e["reason"] for e in events] == ["OperatorAccountMismatch"]
    assert tracker.asked == ["glpat-agentic", "glpat-someone"]
    assert "glpat" not in str(op._TOKEN_ACCOUNTS), "an answer is kept by the token itself"


@pytest.mark.parametrize("silence", [Refused("503"), None], ids=["could-not-ask", "no-answer"])
def test_a_tracker_that_did_not_answer_is_asked_again(monkeypatch, tracker, silence):
    """Only an answer is kept: a tracker down for a minute must not leave the workspace
    unchecked until the operator restarts."""
    from agentic_operator.operator import main as op

    tracker.accounts["glpat-agentic"] = silence
    down = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=[],
                spec=_naming("4471"))
    assert _conditions(down)["OperatorAccountMatchesToken"]["status"] == "Unknown"
    assert down["ready"] is False

    tracker.accounts["glpat-agentic"] = "4471"
    back = _run(op, monkeypatch, op.revalidate_workspace, role=True, events=[],
                status={"conditions": down["conditions"]}, spec=_naming("4471"))
    assert _conditions(back)["OperatorAccountMatchesToken"]["status"] == "True"
    assert back["ready"] is True
    assert tracker.asked == ["glpat-agentic", "glpat-agentic"]


def test_a_secret_the_token_cannot_be_read_from_leaves_it_unknown(monkeypatch, tracker):
    from agentic_operator.operator import main as op

    del tracker.tokens[("t", "token")]
    status = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=[],
                  spec=_naming("4471"))
    said = _conditions(status)["OperatorAccountMatchesToken"]
    assert (said["status"], said["reason"]) == ("Unknown", "TokenAccountUnknown")
    assert "the tracker token could not be read from its Secret (KeyError)" in said["message"]
    assert tracker.asked == []


def test_the_tracker_has_ten_seconds_to_answer(monkeypatch, tracker):
    from agentic_operator.operator import main as op

    _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=[], spec=_naming("4471"))
    assert tracker.bounds == [10.0]


@contextmanager
def _silent_tracker():
    """A tracker that takes the connection and never answers it."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    try:
        yield f"http://127.0.0.1:{server.getsockname()[1]}"
    finally:
        server.close()


def test_a_tracker_that_never_answers_leaves_it_unknown_in_bounded_time(monkeypatch):
    """Its answer is waited for in the workspace's check: one that never came would hold every
    condition with it, a minute each time at the driver's own limit. Through the real driver and
    its client."""
    from agentic_operator.operator import main as op
    from agentic_operator.providers import tracker_provider

    monkeypatch.setattr(op, "tracker_provider", tracker_provider)
    monkeypatch.setattr(op, "_ACCOUNT_LOOKUP_SECONDS", 0.5)
    with _silent_tracker() as url:
        spec = _naming("4471")
        spec["tracker"]["gitlab"]["baseUrl"] = url
        done: list[dict] = []
        check = threading.Thread(daemon=True, target=lambda: done.append(_run(
            op, monkeypatch, op.on_workspace, role=True, status={}, events=[], spec=spec)))
        check.start()
        check.join(10)
        assert done, "the check waited on a tracker that never answers"
    said = _conditions(done[0])["OperatorAccountMatchesToken"]
    assert (said["status"], said["reason"]) == ("Unknown", "TokenAccountUnknown")
    assert "Timeout" in said["message"], said["message"]


# --- the runtime a workspace's turns run in (README.md#runtimes) -----------------------------


def _runtime(ws, exists: bool):
    conditions = {c.type: c for c in validate.evaluate(
        ws, secret_exists=lambda n, k: True, role_exists=lambda r: True,
        runtime_exists=lambda name: exists, default_runtime="claude-agent")}
    return conditions["RuntimeResolvable"], conditions["Ready"]


def test_a_runtime_that_does_not_exist_is_named_and_fails_ready():
    """No image to start a turn in: every turn would be refused, so the workspace is not ready,
    and the condition says who makes a runtime -- a namespace's users cannot."""
    condition, ready = _runtime(_ws(runtimeName="kotlin"), exists=False)
    assert (condition.status, condition.reason) == ("False", "RuntimeMissing")
    assert "'kotlin'" in condition.message and "cluster admin" in condition.message
    assert ready.status == "False"


def test_a_missing_chart_runtime_points_at_the_chart():
    condition, _ = _runtime(_ws(), exists=False)
    assert (condition.status, condition.reason) == ("False", "RuntimeMissing")
    assert "'claude-agent'" in condition.message and "chart" in condition.message


def test_a_runtime_that_exists_passes():
    condition, ready = _runtime(_ws(runtimeName="kotlin"), exists=True)
    assert (condition.status, condition.reason) == ("True", "RuntimePresent")
    assert ready.status == "True"


def test_a_runtime_created_later_makes_the_workspace_ready_and_deleting_it_does_not(
    monkeypatch, runtimes,
):
    """An object the workspace only names: only the timer sees it come and go."""
    from agentic_operator.operator import main as op

    spec = {**BASE, "runtimeName": "kotlin"}
    events: list = []
    first = _run(op, monkeypatch, op.on_workspace, role=True, status={}, events=events,
                 spec=spec)
    assert first["ready"] is False

    runtimes.names.add("kotlin")
    later = _run(op, monkeypatch, op.revalidate_workspace, role=True,
                 status={"conditions": first["conditions"]}, events=events, spec=spec)
    assert later["ready"] is True, "the workspace never recovered on its own"

    events.clear()
    runtimes.names.discard("kotlin")
    gone = _run(op, monkeypatch, op.revalidate_workspace, role=True,
                status={"conditions": later["conditions"]}, events=events, spec=spec)
    assert gone["ready"] is False
    assert {e["reason"] for e in events} == {"RuntimeMissing"}


@pytest.mark.parametrize("named, asked", [(True, "kotlin"), (False, "claude-agent")])
def test_the_check_asks_the_cluster_for_the_workspaces_runtime_by_name(monkeypatch, runtimes,
                                                                       named, asked):
    from agentic_operator.operator import main as op

    spec = {**BASE, "runtimeName": "kotlin"} if named else BASE
    _run(op, monkeypatch, op.revalidate_workspace, role=True, status={}, events=[], spec=spec)
    assert runtimes.asked == [("agentruntimes", asked)]


def test_the_check_asks_for_the_runtime_the_chart_names(monkeypatch, runtimes):
    from agentic_operator.operator import main as op

    monkeypatch.setattr(op.settings, "default_runtime", "house")
    runtimes.names.add("house")
    status = _run(op, monkeypatch, op.revalidate_workspace, role=True, status={}, events=[])
    assert runtimes.asked == [("agentruntimes", "house")]
    assert status["ready"] is True
