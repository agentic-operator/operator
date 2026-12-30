"""The broker: what a turn's pod does beyond itself, done for it (docs/DESIGN.md#the-broker).

A runner's pod holds no credential the code host or the API server accepts. It reaches the
broker with a ServiceAccount token issued for the broker's audience alone, and the broker:

* works out from that token which pod is calling, and from the cluster which conversation, turn,
  step and role that pod is (``identity``);
* forwards the pod's git to the workspace's repository with the code host's token, letting it
  push its conversation's branch and nothing else (``main``, ``pktline``), and fetch the
  workspace's skills (``main``);
* writes the pod's report on its conversation, checked against that turn (``report``).

It runs its own image, ``broker``, as ``agentic-broker``.
"""
