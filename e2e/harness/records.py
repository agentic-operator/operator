"""What a run leaves: one record per scenario -- its issue, its conversation, each turn's
number, role, Job, outcome, notes and commits, its merge requests and pipelines, its findings
and what it could not exercise -- merged into ``report.json`` and ``summary.md``.

Each pytest worker saves its records to ``records-<worker>.jsonl``; ``python -m
e2e.harness.records merge <out>`` merges them once the run is over, with the mocked model's
log (a request it had no answer for is a finding). Nothing is written unscrubbed: every
secret the stack made is replaced first.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

SCRUBBED = "<scrubbed>"


@dataclass
class Turn:
    number: int
    role: str
    job: str
    outcome: str | None
    notes: list[int] = field(default_factory=list)
    commits: list[str] = field(default_factory=list)


@dataclass
class Record:
    scenario: str
    title: str = ""
    outcome: str = "passed"  # passed, failed, not-exercised
    issue: int | None = None
    conversation: str | None = None
    turns: list[Turn] = field(default_factory=list)
    merge_requests: list[str] = field(default_factory=list)
    pipelines: list[int] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    not_exercised: list[str] = field(default_factory=list)


def secrets_of(stack: dict[str, Any]) -> list[str]:
    """What a run's records are scrubbed of: the secrets its stack made (``stack.json``), and
    the model key of the shell it runs in -- the live run's, which no file holds."""
    return [*stack.get("secrets", []), os.environ.get("ANTHROPIC_API_KEY", "")]


def scrub(text: str, secrets: list[str]) -> str:
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(secret, SCRUBBED)
    return text


def save(record: Record, out: Path, worker: str) -> None:
    """Appended to the worker's file, scrubbed of the run's secrets: a record quotes model
    text, and the file is on disk before any merge reads it."""
    out.mkdir(parents=True, exist_ok=True)
    stack = out / "stack.json"
    secrets = secrets_of(json.loads(stack.read_text()) if stack.exists() else {})
    with (out / f"records-{worker}.jsonl").open("a") as file:
        file.write(scrub(json.dumps(asdict(record)), secrets) + "\n")


def merge(out: Path, secrets: list[str], model_log: list[dict[str, Any]],
          host_logs: dict[str, list[dict[str, Any]]] | None = None) -> None:
    """``report.json`` and ``summary.md`` from the workers' records, and the JUnit report --
    which quotes every failed assertion, model text among them -- scrubbed in place."""
    saved = [json.loads(line) for path in sorted(out.glob("records-*.jsonl"))
             for line in path.read_text().splitlines() if line]
    saved.sort(key=lambda r: (r["scenario"], r["title"]))
    (out / "report.json").write_text(scrub(json.dumps(saved, indent=1), secrets))
    (out / "summary.md").write_text(scrub(
        _summary(saved, unheard(model_log, host_logs or {})), secrets))
    junit = out / "junit.xml"
    if junit.exists():
        junit.write_text(scrub(junit.read_text(), secrets))


def unheard(model_log: list[dict[str, Any]],
            host_logs: dict[str, list[dict[str, Any]]]) -> list[str]:
    """What the mocks could not answer as the real service would: each request the mocked
    model refused (status 400 and up), each call a mocked GitLab does not have. A run that met
    one did not test what it claims, whatever its scenarios asserted."""
    said = [_refusal(e) for e in model_log if int(e.get("status") or 200) >= 400]
    said += [f"{name} has no route for {e.get('method')} {e.get('path')}: the product made a "
             f"call the mocked GitLab does not implement; add it as GitLab answers it"
             for name, log in sorted(host_logs.items()) for e in log
             if e.get("kind") == "unknown"]
    return said


def _refusal(entry: dict[str, Any]) -> str:
    if entry.get("status") == 404:
        return (f"the mocked model has no answer for {entry['path']} (404): the CLI made a "
                f"call it does not know; record it with e2e/mock/probe.py")
    return (f"the mocked model answered {entry.get('status')} to {entry['path']}: "
            f"{entry.get('error') or 'no reason given'}")


def _summary(saved: list[dict[str, Any]], unanswered: list[str]) -> str:
    lines = ["# End-to-end run", "", "| Scenario | Outcome | Evidence |", "|---|---|---|"]
    for r in saved:
        evidence = ", ".join(part for part in (
            f"issue {r['issue']}" if r["issue"] is not None else "",
            r["conversation"] or "",
            "turns " + " ".join(f"{t['number']}:{t['outcome']}" for t in r["turns"])
            if r["turns"] else "",
            "commits " + " ".join(c[:8] for t in r["turns"] for c in t["commits"])
            if any(t["commits"] for t in r["turns"]) else "",
            "merge requests " + " ".join(r["merge_requests"]) if r["merge_requests"] else "",
            "pipelines " + " ".join(map(str, r["pipelines"])) if r["pipelines"] else "",
        ) if part)
        lines.append(f"| {r['scenario']} | {r['outcome']} | {evidence} |")
    findings = [f"- {r['scenario']}: {f}" + (f" (issue {r['issue']})" if r["issue"] else "")
                for r in saved for f in r["findings"]]
    findings += [f"- {line}" for line in unanswered]
    lines += ["", "## Findings", "", *(findings or ["None."])]
    skipped = [f"- {r['scenario']}: {why}" for r in saved for why in r["not_exercised"]]
    lines += ["", "## Not exercised", "", *(skipped or ["None."]), ""]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge a run's records into its report.")
    parser.add_argument("command", choices=["merge"])
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    if not (out / "stack.json").exists():
        print(f"no {out / 'stack.json'}: the stack never stood up, so there is nothing to merge")
        return
    stack = json.loads((out / "stack.json").read_text())
    merge(out, secrets_of(stack), *mock_logs(stack))


def mock_logs(stack: dict[str, Any]) -> tuple[list[dict[str, Any]],
                                               dict[str, list[dict[str, Any]]]]:
    """The mocked model's request log and each mocked GitLab's, by name; none in the live
    run, whose services keep no such log."""
    if stack.get("profile") != "mocked":
        return [], {}
    model_log: list[dict[str, Any]] = (
        httpx.get(f"{stack['model']}/_e2e/requests", timeout=10).json()
        if stack.get("model") else [])
    return model_log, {name: httpx.get(f"{url}/_e2e/requests", timeout=10).json()
                       for name, url in (stack.get("hosts") or {}).items()}


if __name__ == "__main__":
    main()
