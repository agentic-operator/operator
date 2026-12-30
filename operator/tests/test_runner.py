

































from world import Tracker, build, plan


def _working(monkeypatch, engine, **status):
    w = build(monkeypatch, engine, status={
        "state": "step-running", "phase": "Running", "turn": 2, "plan": plan("running"),
        **status})
    w.running("conv-engineer-l1-t2")
    return w


def test_a_turns_comment_id_lands_on_its_step_and_none_is_never_invented(monkeypatch, engine):
    """Providers that report no id must not produce an invented or empty value."""
    reported = _working(monkeypatch, engine)
    reported.turn_ends("reported-done", comment=None, commentId="12345")
    assert reported.status.plan[0].comment_id == "12345"

    monkeypatch.setattr(Tracker, "post_comment", lambda self, work_item_id, body: None)
    silent = _working(monkeypatch, engine)
    silent.turn_ends("reported-done")
    assert silent.status.plan[0].comment_id is None
