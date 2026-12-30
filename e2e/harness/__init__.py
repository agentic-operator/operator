"""What the scenarios drive the stack with, and what they read it by: waits, the cluster, the
code hosts as people use them, the mocked model's log, and the records a run leaves."""


class NotExercised(Exception):
    """An assertion this profile cannot make -- the live run has no request log -- recorded as
    not exercised, with why, never as passed."""
