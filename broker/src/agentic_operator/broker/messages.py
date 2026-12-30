"""What the broker tells git when it refuses a push -- git prints it, and a turn that fails on
it puts it in what the issue is told -- and the comment of a turn whose runner it refused. A
person's text, so through ``_()`` (common/i18n.py). The broker's log stays English. One line
each: a ref's reason may not hold a newline."""

from __future__ import annotations

from agentic_operator.common.i18n import _


def not_this_branch(branch: str) -> str:
    return _("not this issue's branch: a turn pushes {branch} and nothing else").format(
        branch=branch)


def no_deleting(branch: str) -> str:
    return _("{branch} is this issue's branch, and a turn does not delete it").format(
        branch=branch)


def with_the_rest() -> str:
    return _("refused with the rest of this push")


def beyond_the_push(asked: str) -> str:
    """``asked``: the capabilities the push asked for beyond what git uses to push."""
    return _("a turn's push may not ask the code host for {asked}").format(asked=asked)


def runner_mismatch(runner: str | None, operator: str, image: str | None, runtime: str | None,
                    base_image: str, *, charts: bool) -> str:
    """A turn's comment when its runner is not of the operator's release (README.md#runtimes).
    ``runner`` None: the runner named no release, as a runner image from before the check.
    ``charts``: the runtime is the chart's, which the chart owns -- mended through its
    ``runner.image``, since an edit to the runtime is undone at the next sync or upgrade."""
    what = (_("is from an earlier release than this operator, version {operator}")
            if runner is None else
            _("is version {runner}, and this operator is version {operator}")).format(
        runner=runner, operator=operator)
    base = (f"`{base_image}`" if base_image else
            _("the runner image of version {operator}").format(operator=operator))
    if charts:
        fix = _("Set the chart's `runner.image` to an image rebuilt FROM {base}.").format(
            base=base)
    else:
        fix = _("Rebuild the image FROM {base}, and point the AgentRuntime `{runtime}` at "
                "it.").format(base=base, runtime=runtime or "?")
    return _(
        "**The agent did not run:** this turn's runner image, `{image}`, {what}. {fix} Nothing "
        "was spent."
    ).format(image=image or "?", what=what, fix=fix)
