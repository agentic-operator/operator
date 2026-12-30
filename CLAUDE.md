# Working agreement

Project-specific rules. The user's global rules still apply.

## Decide by default

Decide, then report the decision, one line of why, and how to reverse it.

Escalate only when the choice is **irreversible**, **spends money**, **changes a security
boundary**, or is **genuinely about the user's organisation** (who may approve, what a role
means here). Everything else — naming, structure, which of two equivalent shapes — is yours.

If the user has already stated a value that settles it, apply it. Do not re-ask.

Wrong: "Which of these four options do you want?"
Right: "Went with X because Y. Change it by Z."

## One thing per session

Take one workstream to a releasable state, then stop and report. Do not chain a second
workstream onto a finished one without being asked.

## Findings go to the issue tracker, not into the conversation

Anything you notice that is not the current task becomes a GitHub issue, and you mention it in
one line at the end. Do not interrupt the task with it, and do not present it as a decision the
user has to make now.

Before raising something as a defect, check whether it is deliberate. A field with no reader
may be a documented roadmap placeholder — see README.md#not-built. Raising a
placeholder as a defect wastes the user's attention and is worse than saying nothing.

## What to pick next

Three labels, and the order between them is the whole mechanism:

- **`now`** — a live risk on the deployed cluster, or the thing the agreed next slice is
  blocked on. Should be a handful. If everything is `now`, nothing is.
- **`next`** — real work, queued. Includes anything that *misleads* a consumer: a control that
  does not control, a status that reports the wrong thing, a field the docs describe wrongly.
  Those rank above new features, because they cost someone a debugging session each.
- **`later`** — agreed it matters, nothing waits on it. Ideas live here too.

`blocked-on-decision` is orthogonal: the work is understood and cannot start until the
maintainer makes a call that is genuinely theirs — what a role means here, whether a
behaviour should be configurable, what an approval is worth. Never guess these to unblock
yourself.

Two rules that keep the list honest, and matter more than the labels:

- **Close what shipped, in the release that ships it.** Stale open issues are why "what next"
  becomes unanswerable: the list stops describing reality and every triage restarts from
  reading code. Half-shipped is a comment saying what remains, not a close.
- **A deliberate gap is not a defect.** README.md#not-built lists what is designed and not built.
  Filing one of those as a bug wastes the maintainer's attention.

## Every decision lands in the repo, in the same commit

A decision that exists only in the conversation will be re-litigated, re-discovered as a bug,
or contradicted. In the same commit that implements it, write it into whichever applies:

- `README.md` — anything a user of the operator must know, and what is not built
  (README.md#not-built). One manual: its examples are the files in `deploy/examples`, and
  `tests/test_docs.py` holds it, its pointers and its tables to the code
- `docs/DESIGN.md` — why the design is this way, for maintainers
- `docs/UPGRADING.md` — anything a consumer must change, per released tag
- the CRD field description — anything a consumer reads from `kubectl explain`
- a test docstring — the failure the test exists to prevent

## Never ship a control that does not work

A config field that validates and does nothing is worse than an absent one: it manufactures
confidence. Either implement it, or delete it, or mark it a ROADMAP PLACEHOLDER in its own CRD
description and in the section that describes it.

Do not declare CRD fields for features that are not built unless they are marked as
placeholders. Most of this repo's defects came from one commit that declared the whole designed
surface as config and implemented a third of it.

## A test that passes when the code is removed guards nothing

For every guard you add, delete or invert the code it protects, run the suite, and confirm the
right test fails. Report that you did. If nothing fails, the test is decorative.

Three failure modes this repo keeps hitting, all invisible to a green suite:

- **the seam** — every piece tested, the wiring between them not. If A produces a value and B
  consumes it, test A→B, not just A and B.
- **the fixture that cannot fail** — the test uses a value that lacks the property that breaks.
  Use production-shaped inputs, not convenient ones.
- **the trigger nobody tested** — the logic is right and nothing runs it. A test that calls a
  handler cannot observe that nothing calls that handler, so a bug living in a decorator, a
  watch, or a route survives every direct-call test. Assert the registration, not only the
  behaviour.

A status derived from another object needs a test across a *change* in that object: create,
assert, change the world, reconcile again, assert recovery. Every condition on AgentWorkspace
latched for a release because each test evaluated a static world exactly once.

Every piece of work decides, on top of its unit and integration tests, whether an end-to-end
scenario (`e2e/scenarios`) must be added, adds it when it must, and says which -- or why none --
in its design note and its report. Prove a new scenario fails against an image without the
change.

## Each app imports its own code and its declared parts

An app imports only its own code and the shared parts its `pyproject.toml` declares; code goes to
`shared/` only when two apps use it. `tests/test_isolation.py` holds both, and
docs/DESIGN.md#build-and-release says why.

## Verify against the artifact, not the build status

A green pipeline means no step failed. It does not mean the thing works. Where a property only
exists in the built image or on the cluster, check it there.

## Be brief

Lead with the answer. No preamble, no recap of what you just did unless asked. If a reply needs
a table, it probably needs three rows, not ten.
