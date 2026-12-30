"""The end-to-end harness's own logic (e2e/harness): its waits and the report a run leaves.

A wait that times out with no word of what it saw costs a rerun to learn anything; a report
that lists a finding without its evidence, or leaks a token into an uploaded artifact, is worse
than none. These parts need no cluster, so they are held here, in the gate.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from e2e.harness import NotExercised, records
from e2e.harness.records import Record, Turn
from e2e.harness.scenario import Scenario, Stack
from e2e.harness.waits import wait_for
from gitserver import serve

pytest_plugins = ["pytester"]

REPO = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self) -> None:
        self.now, self.slept = 0.0, []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_a_wait_returns_the_first_value_and_polls_every_two_seconds():
    clock, answers = Clock(), iter([None, False, "found"])
    assert wait_for("x", lambda: next(answers), timeout=60, clock=clock.time,
                    sleep=clock.sleep) == "found"
    assert clock.slept == [2.0, 2.0]


def test_a_wait_that_times_out_says_what_it_saw():
    """Review Focus 4: the failure carries the status, the events, the last log lines."""
    clock = Clock()

    def check() -> None:
        raise ConnectionError("the API server blinked")

    with pytest.raises(TimeoutError) as timed_out:
        wait_for("turn 2 of main-issue-7 reported", check, timeout=10,
                 context=lambda: "phase: Running\nevent: BackOff", clock=clock.time,
                 sleep=clock.sleep)
    said = str(timed_out.value)
    assert "turn 2 of main-issue-7 reported: not after 10 s" in said
    assert "ConnectionError: the API server blinked" in said
    assert "phase: Running\nevent: BackOff" in said
    assert max(clock.slept) <= 5, "no sleep over five seconds"


def test_scrub_removes_every_secret_value():
    said = records.scrub("token e2e-alice-token and key 0123abcd in the log",
                         ["e2e-alice-token", "0123abcd", ""])
    assert said == "token <scrubbed> and key <scrubbed> in the log"


def _write(out: Path) -> None:
    records.save(Record(scenario="S04", title="a pushing turn", issue=7,
                        conversation="main-issue-7",
                        turns=[Turn(number=2, role="engineer", job="main-issue-7-engineer-l1-t2",
                                    outcome="reported-done", notes=[12],
                                    commits=["abc12345"])]), out, "gw0")
    records.save(Record(scenario="S06", title="one merge request", outcome="failed", issue=8,
                        findings=["two merge request comments, notes 14 and 15"]), out, "gw1")
    records.save(Record(scenario="S07", title="pipelines", outcome="not-exercised",
                        not_exercised=["no pipelines on the mocked GitLab"]), out, "gw1")


def test_the_summary_lists_passes_findings_and_what_was_not_exercised(tmp_path):
    _write(tmp_path)
    records.merge(tmp_path, secrets=[], model_log=[])
    report = json.loads((tmp_path / "report.json").read_text())
    assert [r["scenario"] for r in report] == ["S04", "S06", "S07"]
    assert report[0]["turns"][0]["commits"] == ["abc12345"]
    summary = (tmp_path / "summary.md").read_text()
    assert "| S04 | passed |" in summary and "| S06 | failed |" in summary
    assert "S06: two merge request comments, notes 14 and 15 (issue 8)" in summary
    assert "S07: no pipelines on the mocked GitLab" in summary


def test_the_summary_names_a_request_the_mocked_model_did_not_know(tmp_path):
    """Review Focus 5: after an SDK upgrade, a call the mock has no answer for is a finding
    naming the call, not a timeout somewhere else."""
    _write(tmp_path)
    records.merge(tmp_path, secrets=[], model_log=[
        {"id": 1, "path": "/v1/messages", "status": 200},
        {"id": 2, "path": "/v1/complete", "status": 404}])
    assert "the mocked model has no answer for /v1/complete (404)" in (
        tmp_path / "summary.md").read_text()


def test_the_report_carries_no_secret(tmp_path):
    records.save(Record(scenario="S10", title="integrity", outcome="failed",
                        findings=["the log said token e2e-tracker-token"]), tmp_path, "gw0")
    records.merge(tmp_path, secrets=["e2e-tracker-token"], model_log=[])
    for written in ("report.json", "summary.md"):
        assert "e2e-tracker-token" not in (tmp_path / written).read_text()


# --- the live run's model key: in no file the run writes, scrubbed from every one ------------

KEY = "sk-ant-api03-EXAMPLE-for-the-live-run"


def test_the_merge_scrubs_the_model_key_of_the_shell_it_ran_in(tmp_path, monkeypatch):
    """The live run's key never lands in stack.json, so the merge cannot learn it there: it
    takes it from its environment, and the uploaded report must not carry it."""
    (tmp_path / "stack.json").write_text(json.dumps({"profile": "live", "secrets": ["marker"]}))
    records.save(Record(scenario="S07", outcome="failed",
                        findings=[f"the turn printed {KEY}"]), tmp_path, "gw0")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(sys, "argv", ["records", "merge", str(tmp_path)])
    records.main()
    for written in ("report.json", "summary.md"):
        assert KEY not in (tmp_path / written).read_text()


def test_a_record_is_scrubbed_before_it_is_saved(tmp_path, monkeypatch):
    """A record holds model text -- a finding quotes a comment -- so the file each worker
    writes is scrubbed too, not only the report the merge makes of it."""
    (tmp_path / "stack.json").write_text(json.dumps({"secrets": ["e2e-tracker-token"]}))
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    records.save(Record(scenario="S14", outcome="failed",
                        findings=[f"the comment said {KEY} and e2e-tracker-token"]),
                 tmp_path, "gw0")
    written = (tmp_path / "records-gw0.jsonl").read_text()
    assert KEY not in written and "e2e-tracker-token" not in written
    assert "<scrubbed>" in written


def test_the_merge_scrubs_the_junit_report(tmp_path, monkeypatch):
    """The JUnit report holds every failed assertion's text -- model text among it -- and is
    uploaded beside the summary."""
    (tmp_path / "stack.json").write_text(json.dumps({"profile": "live", "secrets": []}))
    (tmp_path / "junit.xml").write_text(
        f'<testsuite><testcase><failure message="the turn said {KEY}"/></testcase></testsuite>')
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(sys, "argv", ["records", "merge", str(tmp_path)])
    records.main()
    assert KEY not in (tmp_path / "junit.xml").read_text()


def test_the_summary_names_every_request_the_mocked_model_refused(tmp_path):
    """Not only an unknown path: a model the mock has no price for -- what a new side call
    after an SDK upgrade meets -- or a script it cannot read is refused with a 400."""
    _write(tmp_path)
    records.merge(tmp_path, secrets=[], model_log=[
        {"id": 1, "path": "/v1/messages", "status": 200},
        {"id": 2, "path": "/v1/messages", "status": 400,
         "error": "the mocked model has no price for claude-x"}])
    summary = (tmp_path / "summary.md").read_text()
    assert "the mocked model answered 400 to /v1/messages" in summary
    assert "no price for claude-x" in summary


def test_a_wait_whose_context_cannot_be_read_still_says_what_it_waited_for():
    """The context is read at the worst moment -- the cluster may be why the wait timed out --
    so an error reading it is said, not raised in place of the timeout."""
    clock = Clock()

    def broken() -> str:
        raise RuntimeError("the API server blinked")

    with pytest.raises(TimeoutError) as raised:
        wait_for("turn 2", lambda: None, timeout=4, context=broken, clock=clock.time,
                 sleep=clock.sleep)
    assert "turn 2: not after 4 s" in str(raised.value)
    assert "the context could not be read: RuntimeError: the API server blinked" in str(
        raised.value)


DUMPED = """
def test_s99_fails(stack, record):
    assert False, "the scenario failed"
"""

FAKE_STACK = """
from types import SimpleNamespace

import pytest

from e2e.scenarios.conftest import *  # noqa: F403


class Cluster:
    def logs(self, component):
        return f"{component} said KEY"


@pytest.fixture(scope="session")
def stack():
    return SimpleNamespace(cluster=Cluster(), hosts={}, model=SimpleNamespace(url=None),
                           secrets=["KEY"])
"""


def test_a_failed_scenarios_dump_is_scrubbed_by_the_hook_pytest_calls(pytester, monkeypatch):
    """The dump a failure leaves -- the components' logs among it -- goes through the
    makereport hook as pytest registers it, and is scrubbed of the stack's secrets."""
    monkeypatch.setenv("E2E_PROFILE", "mocked")
    monkeypatch.setenv("PYTHONPATH", f"{REPO}:{REPO / 'src'}")
    pytester.makeconftest(FAKE_STACK.replace("KEY", KEY))
    pytester.makepyfile(test_scenarios=DUMPED)
    pytester.runpytest_subprocess("-p", "no:cacheprovider").assert_outcomes(failed=1)
    dumped = pytester.path / "out/e2e/mocked/dumps/test_s99_fails"
    written = {path.name: path.read_text() for path in dumped.iterdir()}
    assert set(written) == {"operator.log", "broker.log", "receiver.log"}
    assert all(KEY not in text and "<scrubbed>" in text for text in written.values()), written


def test_a_failed_scenarios_dump_scrubs_the_model_key(tmp_path, monkeypatch):
    """A failure's dump -- the components' logs among it -- is scrubbed with the stack's
    secrets; the live run's key is one of them though no file holds it."""
    kubeconfig = tmp_path / "kubeconfig.yaml"
    kubeconfig.write_text(json.dumps({
        "apiVersion": "v1", "kind": "Config", "current-context": "c",
        "clusters": [{"name": "k", "cluster": {"server": "https://127.0.0.1:6443"}}],
        "users": [{"name": "u", "user": {"token": "t"}}],
        "contexts": [{"name": "c", "context": {"cluster": "k", "user": "u"}}]}))
    (tmp_path / "stack.json").write_text(json.dumps({
        "profile": "live", "namespace": "agentic-system", "kubeconfig": str(kubeconfig),
        "receiver": "http://k3s", "hosts": {}, "tokens": {}, "workspaces": {},
        "marker_key": "marker", "secrets": ["marker"]}))
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    assert KEY in Stack(tmp_path / "stack.json").secrets


# --- which scenarios a profile runs ---------------------------------------------------------

SCENARIOS = """
import pytest


@pytest.mark.mocked_only
def test_s01_scripted():
    pass


@pytest.mark.live_only
def test_s07_pipelines():
    pass


def test_s99_either():
    pass
"""


@pytest.mark.parametrize(("profile", "skipped", "why"), [
    ("mocked", "S07", "live only"), ("live", "S01", "mocked only")])
def test_each_profile_runs_its_scenarios_and_records_the_others_as_not_exercised(
        pytester, monkeypatch, profile, skipped, why):
    """The scenarios' conftest -- as pytest loads it -- skips a scenario marked for the other
    profile and records it as not exercised, with why, so a run's summary never reads a
    scenario it did not run as passed."""
    monkeypatch.setenv("E2E_PROFILE", profile)
    monkeypatch.setenv("PYTHONPATH", f"{REPO}:{REPO / 'src'}")
    pytester.makeconftest("from e2e.scenarios.conftest import *  # noqa: F403\n")
    pytester.makepyfile(test_scenarios=SCENARIOS)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--strict-markers")
    result.assert_outcomes(passed=2, skipped=1)
    saved = [json.loads(line) for path in (pytester.path / "out/e2e" / profile).glob("records-*")
             for line in path.read_text().splitlines()]
    assert [(r["scenario"], r["outcome"]) for r in saved] == [(skipped, "not-exercised")]
    assert why in saved[0]["not_exercised"][0]


# --- a run that did not test what it claims fails ---------------------------------------------

UNEXPECTED_SKIP = """
import pytest


@pytest.mark.live_only
def test_s07_live():
    pass


@pytest.mark.skip(reason="someone parked it")
def test_s04_parked():
    pass


def test_s99_ran():
    pass
"""

RAN = """
def test_s99_ran():
    pass
"""


def _logs(entries: list[dict[str, Any]]) -> Any:
    """A mock's request log, served as the mocks serve theirs."""
    from fastapi import FastAPI

    app = FastAPI()

    @app.get("/_e2e/requests")
    def requests(since: int = 0) -> list[dict[str, Any]]:
        return entries

    return app


def _mocked_run(pytester: Any, monkeypatch: Any, tests: str, model: str = "",
                hosts: dict[str, str] | None = None) -> Any:
    monkeypatch.setenv("E2E_PROFILE", "mocked")
    monkeypatch.setenv("PYTHONPATH", f"{REPO}:{REPO / 'src'}")
    out = pytester.path / "out/e2e/mocked"
    out.mkdir(parents=True)
    (out / "stack.json").write_text(json.dumps({
        "profile": "mocked", "model": model or None, "hosts": hosts or {}, "secrets": []}))
    pytester.makeconftest("from e2e.scenarios.conftest import *  # noqa: F403\n")
    pytester.makepyfile(test_scenarios=tests)
    return pytester.runpytest_subprocess("-p", "no:cacheprovider")


def test_a_mocked_run_that_skipped_a_scenario_it_should_run_fails(pytester, monkeypatch):
    """pytest is green on a skip; a misplaced marker would drop a scenario from the gate and
    leave only a line in the summary. Only the live run's own scenarios may skip in CI."""
    with serve(_logs([])) as quiet:
        result = _mocked_run(pytester, monkeypatch, UNEXPECTED_SKIP, quiet)
    assert result.ret != 0
    result.stdout.fnmatch_lines(["*test_s04_parked*someone parked it*"])
    assert not [line for line in result.outlines if "test_s07_live" in line and "--" in line]


def test_a_mocked_run_whose_mocks_could_not_answer_fails(pytester, monkeypatch):
    """A request the mocked model refused, or a route a mocked GitLab does not have, is a call
    the CLI or the product made that the run did not answer as the real service would: the
    turn it belonged to proved nothing, whatever its scenario asserted."""
    refused = [{"id": 1, "path": "/v1/messages", "status": 400, "error": "no price for x"}]
    unknown = [{"id": 1, "kind": "unknown", "method": "GET",
                "path": "/api/v4/projects/1/no_such_thing", "status": 404}]
    with serve(_logs(refused)) as model, serve(_logs(unknown)) as host:
        result = _mocked_run(pytester, monkeypatch, RAN, model, {"gitlab-1": host})
    assert result.ret != 0
    result.stdout.fnmatch_lines([
        "*answered 400 to /v1/messages*no price for x*",
        "*gitlab-1 has no route for GET /api/v4/projects/1/no_such_thing*"])


def test_a_mocked_run_that_tested_what_it_claims_passes(pytester, monkeypatch):
    with serve(_logs([{"id": 1, "kind": "rest", "path": "/v1/messages", "status": 200}])) as ok:
        result = _mocked_run(pytester, monkeypatch, RAN, ok, {"gitlab-1": ok})
    assert result.ret == 0, result.stdout.str()


def test_a_missing_request_log_is_a_failure_in_the_mocked_profile():
    """``logged`` lets the live run, which has no request log, record an assertion as not
    exercised. In the mocked profile the log is the evidence: a missing one fails."""

    def scenario(profile: str) -> Scenario:
        stack = SimpleNamespace(profile=profile, hosts={"h": None},
                                workspaces={"main": {"project": "acme/main", "host": "h"}})
        return Scenario(stack, Record(scenario="S01"))  # type: ignore[arg-type]

    with pytest.raises(AssertionError, match="no request log"):
        with scenario("mocked").logged():
            raise NotExercised("no request log")
    live = scenario("live")
    with live.logged():
        raise NotExercised("GitLab CE keeps no request log")
    assert live.record.not_exercised == ["GitLab CE keeps no request log"]


def test_the_gateway_key_check_fails_closed_when_it_cannot_ask():
    """S11 waits until the model gateway no longer lists a closed issue's key, asked from the
    operator's pod. An answer that is not one -- a traceback, the gateway restarting -- must be
    the wait's "not yet", never "dropped": read as dropped, S11 would reopen the issue while the
    key is still listed, the very case it is written to avoid."""
    from e2e.harness.cluster import Cluster

    cluster = Cluster.__new__(Cluster)
    cluster.namespace = "agentic-system"
    said = iter(["True", "False",
                 "urllib.error.URLError: <urlopen error [Errno 111] Connection refused>"])
    cluster.service_address = lambda component, port: ("10.43.0.9", 15000)  # type: ignore[method-assign]
    cluster.run_in = lambda component, code: next(said)  # type: ignore[method-assign]
    assert cluster.gateway_lists_key("main-issue-7") is True
    assert cluster.gateway_lists_key("main-issue-7") is False
    with pytest.raises(RuntimeError, match="Connection refused"):
        cluster.gateway_lists_key("main-issue-7")
