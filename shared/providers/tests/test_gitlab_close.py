













def test_gitlab_reports_a_closed_issue_as_resolved():
    """The tracker owns the notion of finished; the driver translates its word for it."""
    from agentic_operator.providers.gitlab import GitLabClient

    client = GitLabClient(base_url="https://gitlab.com", project_id="1", token="t")
    event = client._parse_issue(
        {"object_attributes": {"iid": 7, "action": "close"}, "project": {"id": 1},
         "user": {"username": "a", "id": 9}, "labels": []}
    )
    assert event is not None and event.kind == "resolved"
