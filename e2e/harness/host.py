"""A code host as people use it -- through python-gitlab, each acting with their own token --
and the mocked services' logs, as evidence.

The mocked GitLab keeps a request log; GitLab CE does not, so on the live run an assertion
needing it raises ``NotExercised``. A cursor (``mark``) cuts the log into windows: what reached
the host after a moment, during one turn. GitLab CE records instead what the mock has no
endpoints for -- push events, pipelines, a branch's commits -- which the live scenarios read.
"""

from __future__ import annotations

from typing import Any

import gitlab
import httpx

from e2e.harness import NotExercised


class Host:
    def __init__(self, url: str, tokens: dict[str, str], keeps_log: bool) -> None:
        self.url, self.tokens, self.keeps_log = url, tokens, keeps_log
        self._clients: dict[str, gitlab.Gitlab] = {}

    def project(self, project: str, *, by: str = "root") -> Any:
        if by not in self._clients:
            self._clients[by] = gitlab.Gitlab(self.url, private_token=self.tokens[by])
        return self._clients[by].projects.get(project)

    # --- what people do -------------------------------------------------------------------

    def new_issue(self, project: str, title: str, description: str, *, by: str,
                  labels: list[str] | None = None) -> int:
        created = self.project(project, by=by).issues.create(
            {"title": title, "description": description, "labels": labels or []})
        return int(created.iid)

    def label(self, project: str, iid: int, label: str, *, by: str) -> None:
        issue = self.project(project, by=by).issues.get(iid)
        issue.labels = [*issue.labels, label]
        issue.save()

    def comment(self, project: str, iid: int, body: str, *, by: str,
                internal: bool = False) -> int:
        notes = self.project(project, by=by).issues.get(iid).notes
        return int(notes.create({"body": body, "internal": internal}).id)

    def edit_note(self, project: str, iid: int, note: int, body: str, *, by: str) -> None:
        found = self.project(project, by=by).issues.get(iid).notes.get(note)
        found.body = body
        found.save()

    def close(self, project: str, iid: int, *, by: str) -> None:
        self._state(project, iid, "close", by)

    def reopen(self, project: str, iid: int, *, by: str) -> None:
        self._state(project, iid, "reopen", by)

    def close_merge_request(self, project: str, mr: int, *, by: str) -> None:
        found = self.project(project, by=by).mergerequests.get(mr)
        found.state_event = "close"
        found.save()

    def fork_merge_request(self, project: str, fork: str, branch: str, title: str,
                           description: str, *, by: str) -> int:
        """A merge request into ``project`` from ``branch`` of ``by``'s fork of it."""
        theirs = self.project(fork, by=by)
        theirs.branches.create({"branch": branch, "ref": "main"})
        return int(theirs.mergerequests.create({
            "source_branch": branch, "target_branch": "main", "title": title,
            "description": description,
            "target_project_id": self.project(project, by=by).id}).iid)

    # --- what is there --------------------------------------------------------------------

    def notes(self, project: str, iid: int) -> list[dict[str, Any]]:
        listed = self.project(project).issues.get(iid).notes.list(get_all=True, sort="asc",
                                                                  order_by="created_at")
        return [dict(note.attributes) for note in listed]

    def merge_requests(self, project: str, branch: str) -> list[dict[str, Any]]:
        listed = self.project(project).mergerequests.list(source_branch=branch, state="all",
                                                          get_all=True)
        return [dict(mr.attributes) for mr in listed]

    def branch_head(self, project: str, branch: str) -> str | None:
        try:
            return str(self.project(project).branches.get(branch).commit["id"])
        except gitlab.exceptions.GitlabGetError:
            return None

    def file(self, project: str, path: str, ref: str) -> str | None:
        try:
            return bytes(self.project(project).files.get(path, ref=ref).decode()).decode()
        except gitlab.exceptions.GitlabGetError:
            return None

    # --- what GitLab CE records (the mocked GitLab has no such endpoints) ------------------

    def commit_titles(self, project: str, branch: str, base: str = "main") -> list[str]:
        """The titles of the commits on ``branch`` and not on ``base``, oldest first."""
        compared = self.project(project).repository_compare(base, branch)
        return [str(c["title"]) for c in dict(compared)["commits"]]

    def changed_paths(self, project: str, branch: str, base: str = "main") -> list[str]:
        """The paths ``branch`` changes from ``base``, sorted."""
        compared = self.project(project).repository_compare(base, branch)
        return sorted(str(d["new_path"]) for d in dict(compared)["diffs"])

    def push_events(self, project: str, branch: str) -> list[dict[str, Any]]:
        """GitLab's record of the pushes to ``branch``, oldest first: the commit each left the
        branch at, and the account that pushed it."""
        events = self.project(project).events.list(action="pushed", sort="asc", get_all=True)
        return [{"sha": str(e.push_data["commit_to"]), "account": str(e.author_username)}
                for e in events if e.push_data.get("ref") == branch]

    def pipelines(self, project: str, branch: str) -> list[dict[str, Any]]:
        """GitLab's pipelines for ``branch``, oldest first: each one's commit, status, the
        account that started it and its jobs."""
        found = self.project(project)
        listed = found.pipelines.list(ref=branch, sort="asc", get_all=True)
        return [{"id": int(p.id), "sha": str(p.sha), "status": str(p.status),
                 "user": str(p.user["username"]),
                 "jobs": [str(job.name) for job in p.jobs.list(get_all=True)]}
                for p in (found.pipelines.get(entry.id) for entry in listed)]

    # --- what reached it ------------------------------------------------------------------

    def mark(self) -> int:
        """A cursor: what reaches the host from now on is ``requests(since=mark)``."""
        entries = self.requests()
        return int(entries[-1]["id"]) if entries else 0

    def requests(self, since: int = 0) -> list[dict[str, Any]]:
        if not self.keeps_log:
            raise NotExercised("GitLab CE keeps no request log")
        entries: list[dict[str, Any]] = httpx.get(f"{self.url}/_e2e/requests",
                                                  params={"since": since}, timeout=10).json()
        return entries

    def pushes(self, project: str, since: int = 0) -> list[dict[str, Any]]:
        """The pushes that reached ``project`` after ``since``: each changed ref and commit."""
        return [{"ref": ref, "sha": sha, "account": entry["account"]}
                for entry in self.requests(since)
                if entry["kind"] == "git" and entry.get("refs")
                and f"/{project}.git/" in entry["path"]
                for ref, sha in entry["refs"].items()]

    def push_options(self, project: str, since: int = 0) -> list[list[str]]:
        """The options each push to ``project`` after ``since`` carried, of those that carried
        any: what GitLab would have acted on."""
        return [entry["options"] for entry in self.requests(since)
                if entry["kind"] == "git" and entry.get("options")
                and f"/{project}.git/" in entry["path"]]

    def git_requests(self, project: str, since: int = 0) -> list[dict[str, Any]]:
        return [e for e in self.requests(since)
                if e["kind"] == "git" and f"/{project}.git/" in e["path"]]

    def _state(self, project: str, iid: int, event: str, by: str) -> None:
        issue = self.project(project, by=by).issues.get(iid)
        issue.state_event = event
        issue.save()


class ModelLog:
    """The mocked model's request log: what each turn's CLI sent and was answered."""

    def __init__(self, url: str | None) -> None:
        self.url = url

    def requests(self, issue_title: str = "") -> list[dict[str, Any]]:
        if self.url is None:
            raise NotExercised("the live run's model keeps no request log")
        entries: list[dict[str, Any]] = httpx.get(f"{self.url}/_e2e/requests", timeout=10).json()
        return [e for e in entries if issue_title in (e.get("issue") or "")]

    def tool_results(self, issue_title: str) -> list[str]:
        return [result for entry in self.requests(issue_title)
                for result in entry.get("tool_results") or []]
