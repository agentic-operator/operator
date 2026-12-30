---
description: Check one area for declared-but-unimplemented behaviour, report only
---
Audit this area and report — change nothing: $ARGUMENTS

For each thing the CRD, README or DESIGN promises:
- is it implemented?
- if not, is it marked a ROADMAP PLACEHOLDER (README.md#not-built)? Placeholders are fine and
  are NOT findings.
- if implemented, does a test fail when it stops working? Prove it by removal, don't assume.

Report a table: promise | implemented | tested | verdict. Findings only, ranked by what a
silent failure would cost. No fixes, no commits.
