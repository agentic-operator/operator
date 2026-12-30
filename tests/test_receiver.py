













def test_the_receiver_may_delete_conversations():
    """Without the RBAC the delete 403s and a resolved item keeps its conversation forever."""
    from pathlib import Path

    rbac = (Path(__file__).resolve().parents[1]
            / "deploy/chart/agentic-operator/templates/rbac.yaml").read_text()
    receiver_block = rbac.split("Receiver")[1]
    assert '"delete"' in receiver_block
