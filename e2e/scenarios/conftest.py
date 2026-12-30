"""The scenarios' fixtures: the stack ``e2e.bootstrap`` set up, a scenario on a workspace, and
the record each test leaves -- with, when it fails, a dump of what the stack looked like."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from e2e.harness import records
from e2e.harness.records import Record
from e2e.harness.scenario import Scenario, Stack

PROFILE = os.environ.get("E2E_PROFILE", "mocked")
OUT = Path("out/e2e") / PROFILE
# A scenario marked for one profile is skipped by the other, and recorded as not exercised.
ONLY = {
    "mocked_only": ("mocked", "mocked only: scripted for the mocked model, or reads the mocked "
                              "GitLab's request log"),
    "live_only": ("live", "live only: needs GitLab CE, its runner or the real model"),
}


def pytest_configure(config: pytest.Config) -> None:
    for marker, (_, why) in ONLY.items():
        config.addinivalue_line("markers", f"{marker}: {why}")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        why = _not_here(item)
        if why:
            item.add_marker(pytest.mark.skip(reason=why))


# A run that did not test what it claims fails, though pytest would pass it: a scenario
# skipped that this profile should run (a misplaced marker drops it from the gate), or -- in
# the mocked profile -- a call the mocks could not answer as the real service would.
UNTESTED: list[str] = []


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    other = [marker for marker, (profile, _) in ONLY.items() if profile != PROFILE]
    if report.skipped and not any(marker in report.keywords for marker in other):
        why = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr
        UNTESTED.append(f"{report.nodeid} was skipped -- {why}")


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session: pytest.Session) -> None:
    if hasattr(session.config, "workerinput"):
        return  # a pytest-xdist worker's: the controller, which sees every report, decides
    stack = OUT / "stack.json"
    if PROFILE == "mocked" and stack.exists():
        try:
            UNTESTED.extend(records.unheard(*records.mock_logs(json.loads(stack.read_text()))))
        except Exception as exc:  # the mocks down at the end of a run is itself a failure
            UNTESTED.append(f"the mocks' request logs could not be read: {exc}")
    if UNTESTED:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter: Any) -> None:
    if UNTESTED:
        terminalreporter.section("the run did not test what it claims", red=True)
        for line in UNTESTED:
            terminalreporter.write_line(line)


@pytest.fixture(scope="session")
def stack() -> Stack:
    return Stack(OUT / "stack.json")


@pytest.fixture
def record(request: pytest.FixtureRequest) -> Iterator[Record]:
    name = request.node.name
    kept = Record(scenario=_scenario(name), title=name)
    request.node.e2e_record = kept
    yield kept
    records.save(kept, OUT, _worker())


@pytest.fixture
def scenario(stack: Stack, record: Record) -> Scenario:
    return Scenario(stack, record)


@pytest.fixture
def scenario_on(stack: Stack, record: Record) -> Callable[[str], Scenario]:
    """A scenario on another workspace than main: budget, left, right."""
    return lambda workspace: Scenario(stack, record, workspace)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]) -> Any:
    report = yield
    why = _not_here(item)
    if report.when == "setup" and report.skipped and why:
        records.save(Record(scenario=_scenario(item.name), title=item.name,
                            outcome="not-exercised", not_exercised=[f"{why} ({item.name})"]),
                     OUT, _worker())
    kept: Record | None = getattr(item, "e2e_record", None)
    if kept is not None and report.when == "call" and report.failed:
        kept.outcome = "failed"
        crash = getattr(report.longrepr, "reprcrash", None)
        kept.findings.append(str(crash.message) if crash else str(report.longrepr))
        try:
            _dump(item, kept)
        except Exception as exc:  # a dump must never hide the failure it was for
            kept.findings.append(f"the dump itself failed: {type(exc).__name__}: {exc}")
    return report


def _not_here(item: pytest.Item) -> str | None:
    """Why this run's profile does not run the scenario; None when it does."""
    return next((why for marker, (profile, why) in ONLY.items()
                 if item.get_closest_marker(marker) and profile != PROFILE), None)


def _scenario(name: str) -> str:
    found = re.match(r"test_(s\d+|n\d+|smoke)", name)
    return (found.group(1) if found else name).upper()


def _worker() -> str:
    return os.environ.get("PYTEST_XDIST_WORKER", "gw0")


def _dump(item: pytest.Item, kept: Record) -> None:
    """What the stack looked like when the scenario failed: its conversation, its events, the
    components' logs and the code hosts' and model's logs -- scrubbed, and no Secret."""
    stack: Stack = item.funcargs.get("stack")  # type: ignore[attr-defined]
    if stack is None:
        return
    where = OUT / "dumps" / item.name
    where.mkdir(parents=True, exist_ok=True)
    found: dict[str, str] = {}
    if kept.conversation:
        conversation = stack.cluster.conversation(kept.conversation)
        found["conversation.yaml"] = yaml.safe_dump(conversation, sort_keys=False)
        found["events.yaml"] = yaml.safe_dump(stack.cluster.events(kept.conversation))
    for component in ("operator", "broker", "receiver"):
        found[f"{component}.log"] = stack.cluster.logs(component)
    for name, host in stack.hosts.items():
        if host.keeps_log:
            found[f"{name}.json"] = json.dumps(host.requests(), indent=1)
    if stack.model.url:
        found["model.json"] = json.dumps(stack.model.requests(), indent=1)
    for name, text in found.items():
        (where / name).write_text(records.scrub(text, stack.secrets))
