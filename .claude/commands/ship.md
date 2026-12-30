---
description: Take one change to a releasable state, decide-by-default, report briefly
---
Take this to a releasable state without checking in on decisions I can reverse: $ARGUMENTS

Follow CLAUDE.md. Specifically:

1. Implement it. Decide the shape yourself; escalate only irreversible, money, security, or
   org-policy choices.
2. Test it, then prove each guard by removing the code it protects and confirming the right
   test fails. Cover the seams, not just the units.
3. Write the decision into DESIGN.md / UPGRADING.md / the CRD description / a test docstring,
   in the same commit.
4. Run lint, typecheck, tests and helm lint. Commit.
5. Report in under 10 lines: what changed, what I must do (if anything), what you deliberately
   did not do. Anything you noticed off-task goes to a GitHub issue, one line each at the end.

Do not start a second workstream after this one.
