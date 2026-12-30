"""GitLab CE for the live run: what the mocked GitLab's seeds hold, made through GitLab's API.

Run in the driver once ``e2e/stack.sh live-gitlab live`` has made a token for GitLab's root
(``out/e2e/live/root-token``; the root's password is GitLab's own, never printed):
``python -m e2e.live.gitlab_ce``. It allows webhooks to the stack's private addresses, makes the
accounts and their tokens, the group ``acme`` with the projects ``main`` and ``budget`` -- each a
README on a protected ``main`` and a one-job pipeline -- the members at the seeds' access levels,
and an instance runner. It writes ``out/e2e/live/gitlab.json`` (the accounts' ids and tokens),
which ``e2e.bootstrap --profile live`` reads, and ``runner-token``, which ``e2e/stack.sh
live-runner live`` registers.

A hook's signing token is GitLab 19's to take, never to give: ``POST /projects/:id/hooks`` takes
``signing_token`` (``whsec_`` and a base64 32-byte key) and never returns it, so
``e2e.bootstrap._hook`` makes it and keeps it, as for the mocks.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import date, timedelta
from functools import partial
from pathlib import Path

import gitlab

from e2e.fixtures import Net
from e2e.harness.waits import wait_for

OUT = Path("out/e2e/live")
PIPELINE = "check:\n  script:\n    - test -f README.md\n"
DEVELOPER, MAINTAINER = 30, 40
# The seeds' people and access levels (e2e/seeds/gitlab-1.yaml); mallory is no member.
PEOPLE = {"agentic": DEVELOPER, "pusher": DEVELOPER, "alice": DEVELOPER, "bob": MAINTAINER,
          "mallory": None}
PROJECTS = ("main", "budget")


def main() -> None:
    url = f"http://{Net(os.environ.get('E2E_NET', '172.31.250')).gitlab}"
    root_token = (OUT / "root-token").read_text().strip()
    gl = gitlab.Gitlab(url, private_token=root_token)
    gl.auth()
    if gl.user is None:
        raise SystemExit("GitLab did not say whose the root token is")
    root_id = gl.user.id

    settings = gl.settings.get()
    settings.allow_local_requests_from_web_hooks_and_services = True
    settings.save()

    expires = (date.today() + timedelta(days=2)).isoformat()
    accounts = {}
    for name in PEOPLE:
        user = gl.users.create({"username": name, "name": name, "email": f"{name}@e2e.test",
                                "password": secrets.token_urlsafe(24), "skip_confirmation": True})
        token = user.personal_access_tokens.create(
            {"name": "e2e", "scopes": ["api", "read_repository", "write_repository"],
             "expires_at": expires})
        accounts[name] = {"id": user.id, "token": token.token}

    group = gl.groups.create({"name": "acme", "path": "acme"})
    for name in PROJECTS:
        project = gl.projects.create({"name": name, "path": name, "namespace_id": group.id,
                                      "initialize_with_readme": True, "default_branch": "main"})
        project.files.create({"file_path": ".gitlab-ci.yml", "branch": "main",
                              "content": PIPELINE, "commit_message": "a one-job pipeline"})
        # The mocked GitLab refuses a developer's push to main; GitLab does so by its default
        # protection (fully protected), which it applies a moment after making the project, not
        # with it. Fail here rather than run S14 on a main a developer may push to.
        protected = wait_for(f"main of acme/{name} protected",
                             partial(project.protectedbranches.get, "main"), timeout=60)
        pushers = {a["access_level"] for a in protected.push_access_levels}
        if pushers != {MAINTAINER}:
            raise SystemExit(f"main of acme/{name} is not protected as the seeds' is: "
                             f"push access levels {sorted(pushers)}")
        for person, level in PEOPLE.items():
            if level is not None:
                project.members.create({"user_id": accounts[person]["id"],
                                        "access_level": level})

    runner = gl.user.runners.create({"runner_type": "instance_type", "run_untagged": True,
                                     "description": "e2e shell runner"})
    (OUT / "runner-token").write_text(str(runner.token))
    (OUT / "gitlab.json").write_text(json.dumps({
        "url": url, "root": {"id": root_id, "token": root_token}, "accounts": accounts,
    }, indent=1))
    print(f"GitLab CE is set up: {url}")


if __name__ == "__main__":
    main()
