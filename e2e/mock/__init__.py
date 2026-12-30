"""The two stand-ins the suite runs the product against: a GitLab and a Claude API. Each is held
to what it stands for -- the product's own GitLab client and webhook parser run against the one,
the pinned Claude CLI against the other -- and is never more lenient than it."""
