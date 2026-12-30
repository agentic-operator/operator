"""What a work turn returns: whether its step is done, and what to tell the thread.

Provider-neutral, like ``models.plan``: the schema is handed to the provider as a hint, and this
model is applied on every ingest, whatever produced the object.

A clean stop is not a finished step. An agent that stops to ask a question stops exactly as
cleanly as one that met its objective, and the SDK reports both as success. Marking both done
meant a comment answering the question started the NEXT step, and nothing ever resumed this
one. Only the agent knows which it was, so it says -- and when it does not say, the step is not
treated as done.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StepReport(BaseModel):
    # Untrusted model output, as in models.plan: a field we do not recognise is rejected.
    model_config = ConfigDict(extra="forbid")

    # The schema is the only part of the contract every provider sees, so the descriptions
    # carry its meaning. A role's prompt is the consumer's, and does not mention it.
    outcome: Literal["done", "blocked"] = Field(
        description=(
            "done: your part of this is finished, and the next step may start. "
            "blocked: you cannot finish it without a person -- an answer, a decision, or access."
        ),
    )
    # Prose for the issue thread. Not length-bounded: an over-long summary would reject the whole
    # report and lose a valid "done" with it. What is posted is truncated on the way to the issue.
    summary: str = Field(
        description=(
            "For the issue thread: what you did. If you are blocked, exactly what you need "
            "and from whom."
        ),
    )
