"""What the broker reads of a push, and how it refuses one -- the parts of git's protocol it
speaks. The real git client is in tests/test_broker_git.py; this is the parser and the answer,
with the inputs git sends and some it never would."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from agentic_operator.broker import pktline
from agentic_operator.broker.pktline import Command, Malformed, Push

OLD = "1" * 40
NEW = "2" * 40
ZERO = "0" * 40
BRANCH = "agentic/issue-7"
# As git 2.39 writes them after the first command's NUL: a space first.
CAPS = " report-status side-band-64k quiet object-format=sha1 agent=git/2.39.5"


def pkt(text: str | bytes) -> bytes:
    data = text.encode() if isinstance(text, str) else text
    return b"%04x" % (len(data) + 4) + data


def push_body(*commands: tuple[str, str, str], caps: str = CAPS, shallow: tuple[str, ...] = (),
              pack: bytes = b"PACK\x00\x00\x00\x02rest-of-the-pack") -> bytes:
    lines = [pkt(f"shallow {oid}\n") for oid in shallow]
    for i, (old, new, ref) in enumerate(commands):
        line = f"{old} {new} {ref}"
        lines.append(pkt(f"{line}\0{caps}\n" if i == 0 else f"{line}\n"))
    return b"".join(lines) + b"0000" + pack


async def _chunks(body: bytes, size: int) -> AsyncIterator[bytes]:
    for i in range(0, len(body), size):
        yield body[i:i + size]


def read(body: bytes, size: int = 7) -> tuple[Push, pktline.Reader]:
    """The push in ``body``, delivered ``size`` bytes at a time: a body arrives in pieces,
    and a pkt-line is not where they break."""
    reader = pktline.Reader(_chunks(body, size))
    return asyncio.run(pktline.read_push(reader)), reader


# --- reading a push -------------------------------------------------------------------------------


def test_a_push_is_its_commands_and_the_capabilities_on_the_first():
    push, _ = read(push_body((ZERO, NEW, f"refs/heads/{BRANCH}"), (OLD, NEW, "refs/tags/v1")))
    assert push.commands == [Command(ZERO, NEW, f"refs/heads/{BRANCH}"),
                             Command(OLD, NEW, "refs/tags/v1")]
    assert {"report-status", "side-band-64k"} <= push.capabilities and push.reports


def test_a_shallow_clones_push_is_read_past_its_shallow_lines():
    push, _ = read(push_body((OLD, NEW, f"refs/heads/{BRANCH}"), shallow=("3" * 40,)))
    assert push.commands == [Command(OLD, NEW, f"refs/heads/{BRANCH}")]


def test_a_sha256_repositorys_push_is_read():
    push, _ = read(push_body(("a" * 64, "b" * 64, f"refs/heads/{BRANCH}")))
    assert push.commands[0].new == "b" * 64


def test_the_whole_body_is_replayed_unchanged_after_its_commands_are_read():
    """What is forwarded is what git sent, byte for byte: the commands read and the pack."""
    body = push_body((OLD, NEW, f"refs/heads/{BRANCH}"), pack=b"PACK" + bytes(range(256)) * 40)

    async def replayed() -> bytes:
        reader = pktline.Reader(_chunks(body, 13))
        await pktline.read_push(reader)
        return b"".join([chunk async for chunk in reader.replay()])

    assert asyncio.run(replayed()) == body


@pytest.mark.parametrize("body, why", [
    (b"00zzcommands", "not a pkt-line"),
    (b"0001", "pkt-line length 1"),
    (pkt(f"{OLD} {NEW} refs/heads/x\0{CAPS}\n")[:30], "ended inside"),
    (pkt(f"{OLD} {NEW}\0{CAPS}\n") + b"0000", "not a ref update"),
    (pkt(f"{OLD[:-1]}g {NEW} refs/heads/x\0{CAPS}\n") + b"0000", "not a ref update"),
    (pkt(f"push-cert\0{CAPS}\n") + b"0000", "a signed push"),
], ids=["not-hex", "delim", "cut-short", "two-fields", "bad-oid", "signed"])
def test_what_is_not_a_readable_push_is_malformed(body, why):
    with pytest.raises(Malformed, match=why):
        read(body)


def test_commands_past_the_limit_are_not_read_on():
    """However many refs a push names, the broker reads a bounded amount before deciding."""
    many = [(OLD, NEW, f"refs/heads/b{i:05d}") for i in range(2000)]
    with pytest.raises(Malformed, match="more than"):
        read(push_body(*many))


def test_a_client_that_asks_for_no_report_cannot_be_refused_and_is_said_so():
    """Without report-status, git reads any 200 as success: there is no refusing it in git's
    words, so the broker does not answer it with one."""
    push, _ = read(push_body((OLD, NEW, "refs/heads/main"), caps="side-band-64k"))
    assert not push.reports


@pytest.mark.parametrize("caps", [
    " report-status\tpush-options",
    " report-status push-options\0side-band-64k",
    " report-status\rquiet",
    " report-status  quiet",
    " report-status ",
    "  report-status",
    " report-status agent=git/2.39.5\x0bpush-options",
    " report-status agent=gît",
], ids=["tab", "second-nul", "cr", "two-spaces", "trailing-space", "two-leading-spaces",
        "vertical-tab", "not-ascii"])
def test_capabilities_git_would_not_write_are_malformed(caps):
    """git's client writes a space, then printable words one space apart. git's receive-pack
    reads more -- a tab or a CR between words, a list a second NUL cuts short -- so what the
    broker read as one word could be two to the code host, ``push-options`` one of them.
    Only git's own spelling is read: then the words are the same on both sides."""
    with pytest.raises(Malformed, match="capabilities"):
        read(push_body((OLD, NEW, f"refs/heads/{BRANCH}"), caps=caps))


def test_capabilities_without_the_space_git_writes_first_are_read_too():
    push, _ = read(push_body((OLD, NEW, f"refs/heads/{BRANCH}"), caps=CAPS.lstrip()))
    assert push.capabilities == frozenset(CAPS.split())


def test_capabilities_on_a_later_command_are_malformed():
    """git's client names them on the first command. git's receive-pack reads them on any, so a
    later command could ask for what the first did not."""
    body = (pkt(f"{OLD} {NEW} refs/heads/{BRANCH}\0{CAPS}\n")
            + pkt(f"{OLD} {NEW} refs/heads/{BRANCH}\0push-options\n") + b"0000")
    with pytest.raises(Malformed, match="later command"):
        read(body)


# --- what may be pushed ---------------------------------------------------------------------------


@pytest.mark.parametrize("old, new", [(ZERO, NEW), (OLD, NEW), (NEW, OLD)],
                         ids=["create", "move", "force"])
def test_the_conversations_branch_may_be_created_moved_and_forced(old, new):
    push = Push([Command(old, new, f"refs/heads/{BRANCH}")], frozenset())
    assert pktline.refusals(push, BRANCH) == []


@pytest.mark.parametrize("ref", [
    "refs/heads/main", "refs/heads/agentic/issue-70", "refs/heads/agentic/issue-7/x",
    "refs/tags/v1", "refs/notes/commits", "refs/heads/AGENTIC/ISSUE-7", BRANCH, "HEAD",
], ids=["main", "another-issue", "below-it", "tag", "notes", "case", "unqualified", "head"])
def test_any_other_ref_is_refused(ref):
    [(refused, why)] = pktline.refusals(Push([Command(OLD, NEW, ref)], frozenset()), BRANCH)
    assert refused == ref and "not this issue's branch" in why and BRANCH in why


def test_the_conversations_branch_may_not_be_deleted():
    [(_, why)] = pktline.refusals(
        Push([Command(OLD, ZERO, f"refs/heads/{BRANCH}")], frozenset()), BRANCH)
    assert "does not delete it" in why


def test_one_refused_ref_refuses_the_whole_push():
    """Half of a turn's push is never what was meant."""
    push = Push([Command(OLD, NEW, f"refs/heads/{BRANCH}"), Command(OLD, NEW, "refs/heads/main")],
                frozenset())
    refused = dict(pktline.refusals(push, BRANCH))
    assert set(refused) == {f"refs/heads/{BRANCH}", "refs/heads/main"}
    assert refused[f"refs/heads/{BRANCH}"] == "refused with the rest of this push"


@pytest.mark.parametrize("asked", [
    "push-options", "push-options=1", "x-next-capability", "side-band", "side-band-64k=1",
], ids=["push-options", "with-a-value", "unknown", "side-band", "a-flag-with-a-value"])
def test_a_push_that_asks_the_code_host_for_more_than_the_push_is_refused(asked):
    """GitLab acts on a push's options with the code host's token: a merge request opened and
    set to merge itself, CI variables, secret detection skipped. A push may ask only for
    what git writes to push, word for word; anything else, known or not, refuses it, named.

    Word for word, because receive-pack reads a word its own way: ``side-band``, which git's
    push never writes, it ignores, and ``side-band-64k=1`` it takes for ``side-band-64k`` -- so
    the broker would read the code host's answer in another shape than it was sent, and a push
    that landed would go unrecorded."""
    push = pushed((OLD, NEW, f"refs/heads/{BRANCH}"), caps=f"{CAPS} {asked}")
    assert pktline.refusals(push, BRANCH) == [
        (f"refs/heads/{BRANCH}", f"a turn's push may not ask the code host for {asked}")]


def test_what_git_asks_for_to_push_is_allowed():
    """All git's push writes: report-status of either version, side-band-64k, quiet, and when
    asked atomic and a session id -- besides its agent and object format."""
    caps = (" report-status report-status-v2 side-band-64k quiet atomic "
            "object-format=sha1 agent=git/2.39.5 session-id=20261204T101010.000000Z-H0-P1")
    assert pktline.refusals(pushed((OLD, NEW, f"refs/heads/{BRANCH}"), caps=caps), BRANCH) == []


def test_a_ref_refused_for_itself_says_why_beside_a_refused_capability():
    push = pushed((OLD, NEW, f"refs/heads/{BRANCH}"), (OLD, NEW, "refs/heads/main"),
                  caps=f"{CAPS} push-options")
    refused = dict(pktline.refusals(push, BRANCH))
    assert "not this issue's branch" in refused["refs/heads/main"]
    assert refused[f"refs/heads/{BRANCH}"] == (
        "a turn's push may not ask the code host for push-options")


# --- the answer -----------------------------------------------------------------------------------


def _packets(data: bytes) -> list[bytes | None]:
    out: list[bytes | None] = []
    while data:
        length = int(data[:4], 16)
        if length == 0:
            out.append(None)
            data = data[4:]
            continue
        out.append(data[4:length])
        data = data[length:]
    return out


def test_a_refusal_reads_as_receive_pack_would_give_it():
    push = Push([Command(OLD, NEW, "refs/heads/main")], frozenset({"report-status"}))
    answer = pktline.refusal(push, pktline.refusals(push, BRANCH))
    lines = _packets(answer)
    assert lines[0] == b"unpack ok\n" and lines[-1] is None
    assert lines[1].startswith(b"ng refs/heads/main not this issue's branch")


@pytest.mark.parametrize("band, size", [("side-band-64k", 65515), ("side-band", 995)])
def test_a_refusal_comes_in_the_side_band_git_asked_for(band, size):
    """Asked for a side-band, git reads the report from band 1 and nothing else: a report sent
    outside it is lost, and the push reads as broken rather than refused."""
    # Enough refs that the report outgrows one packet of either band.
    commands = [Command(OLD, NEW, f"refs/heads/{'x' * 200}-{i}") for i in range(300)]
    push = Push(commands, frozenset({"report-status", band}))
    answer = pktline.refusal(push, pktline.refusals(push, BRANCH))
    packets = _packets(answer)
    assert packets[-1] is None
    bands = packets[:-1]
    assert all(p is not None and p[:1] == b"\x01" and len(p) - 1 <= size for p in bands)
    report = b"".join(p[1:] for p in bands if p is not None)
    inner = _packets(report)
    assert inner[0] == b"unpack ok\n" and inner[-1] is None
    assert len(inner) == len(commands) + 2 and len(bands) > 1


# --- what the code host answered --------------------------------------------------------------
#
# The broker records a push only on the code host's own word that it took it: the
# report-status receive-pack answers, in the side-band git asked for.

REF = f"refs/heads/{BRANCH}"


def answer(*lines: str, band: bytes | None = b"\x01", progress: bool = True) -> bytes:
    """receive-pack's answer: its report-status of ``lines``, inside side-band ``band``, with a
    progress message beside it as git prints for the person pushing."""
    report = b"".join(pkt(f"{line}\n") for line in lines) + b"0000"
    if band is None:
        return report
    side = pkt(b"\x02remote: Resolving deltas: 100% (1/1)\n") if progress else b""
    return side + b"".join(pkt(band + report[i:i + 900]) for i in range(0, len(report), 900)) \
        + b"0000"


def pushed(*commands: tuple[str, str, str], caps: str = CAPS) -> Push:
    push, _ = read(push_body(*commands, caps=caps))
    return push


def test_a_push_the_code_host_took_landed_at_the_commit_it_asked_for():
    push = pushed((OLD, NEW, REF))
    assert pktline.landed(answer("unpack ok", f"ok {REF}"), push, BRANCH) == NEW


def test_a_new_branch_landed_too():
    push = pushed((ZERO, NEW, REF))
    assert pktline.landed(answer("unpack ok", f"ok {REF}"), push, BRANCH) == NEW


def test_a_report_spread_over_several_band_packets_is_read_whole():
    push = pushed((OLD, NEW, REF))
    long = "ok " + REF
    raw = answer("unpack ok", long)
    # Cut band 1 into one-byte packets: the report is band 1's data put back together.
    report = b"".join(pkt(f"{line}\n") for line in ("unpack ok", long)) + b"0000"
    split = b"".join(pkt(b"\x01" + report[i:i + 1]) for i in range(len(report))) + b"0000"
    assert pktline.landed(raw, push, BRANCH) == pktline.landed(split, push, BRANCH) == NEW


@pytest.mark.parametrize("lines", [
    ("unpack ok", f"ng {REF} pre-receive hook declined"),
    ("unpack index-pack abnormal exit", f"ng {REF} unpacker error"),
    ("unpack ok", "ok refs/heads/another"),
    (),
], ids=["ng", "unpack-failed", "another-ref", "empty"])
def test_a_push_the_code_host_did_not_take_landed_nowhere(lines):
    push = pushed((OLD, NEW, REF))
    assert pktline.landed(answer(*lines), push, BRANCH) is None


def test_an_error_on_band_3_is_a_push_that_did_not_land():
    push = pushed((OLD, NEW, REF))
    raw = pkt(b"\x03fatal: the remote end hung up\n") + b"0000"
    assert pktline.landed(raw, push, BRANCH) is None
    # Whatever band 1 said before it: the code host gave up on the push.
    report = b"".join(pkt(f"{line}\n") for line in ("unpack ok", f"ok {REF}")) + b"0000"
    after = pkt(b"\x01" + report) + pkt(b"\x03fatal: hook timed out\n") + b"0000"
    assert pktline.landed(after, push, BRANCH) is None


def test_a_pack_the_code_host_could_not_unpack_landed_nowhere_whatever_follows():
    push = pushed((OLD, NEW, REF))
    assert pktline.landed(answer("unpack index-pack failed", f"ok {REF}"), push, BRANCH) is None


def test_a_client_that_asked_for_no_side_band_is_answered_without_one():
    push = pushed((OLD, NEW, REF), caps="report-status agent=git/2.39.5")
    assert pktline.landed(answer("unpack ok", f"ok {REF}", band=None), push, BRANCH) == NEW


def test_the_commit_the_code_host_says_it_wrote_is_the_one_that_landed():
    """report-status-v2: a hook on the code host may write another commit than the one pushed,
    and says so after the ``ok`` it amends."""
    push = pushed((OLD, NEW, REF), caps="report-status-v2 side-band-64k")
    written = "3" * 40
    raw = answer("unpack ok", f"ok {REF}", f"option old-oid {OLD}", f"option new-oid {written}")
    assert pktline.landed(raw, push, BRANCH) == written


def test_an_update_the_code_host_moved_to_another_ref_did_not_land_on_the_branch():
    push = pushed((OLD, NEW, REF), caps="report-status-v2 side-band-64k")
    raw = answer("unpack ok", f"ok {REF}", "option refname refs/heads/elsewhere")
    assert pktline.landed(raw, push, BRANCH) is None


def test_options_after_a_refused_update_amend_nothing():
    push = pushed((OLD, NEW, REF), caps="report-status-v2 side-band-64k")
    raw = answer("unpack ok", f"ng {REF} declined", f"option new-oid {'3' * 40}")
    assert pktline.landed(raw, push, BRANCH) is None
    # An option amends the update it follows, not one before a refusal in between.
    raw = answer("unpack ok", f"ok {REF}", "ng refs/heads/other declined",
                 f"option new-oid {'3' * 40}")
    assert pktline.landed(raw, push, BRANCH) == NEW


def test_a_push_that_asked_nothing_of_the_branch_landed_nowhere_whatever_is_said():
    """git's probe carries no commands; a deletion is refused before it is forwarded."""
    assert pktline.landed(answer("unpack ok", f"ok {REF}"), Push([], frozenset()), BRANCH) is None
    deletion = Push([Command(OLD, ZERO, REF)], frozenset({"report-status"}))
    assert pktline.landed(answer("unpack ok", f"ok {REF}", band=None), deletion, BRANCH) is None


_TOOK = b"".join(pkt(f"{line}\n") for line in ("unpack ok", f"ok {REF}")) + b"0000"


@pytest.mark.parametrize("raw", [
    b"zzzz",
    pkt(b"\x02remote: still working\n"),
    pkt(b"\x01")[:-1],
    b"0003",
    # A report that would read as taken, beside a band no side-band has: not git's answer.
    pkt(b"\x01" + _TOOK) + pkt(b"\x05odd band") + b"0000",
], ids=["not-hex", "no-flush", "cut-short", "length-under-four", "unknown-band"])
def test_an_answer_that_is_no_report_status_is_malformed(raw):
    push = pushed((OLD, NEW, REF))
    with pytest.raises(Malformed):
        pktline.landed(raw, push, BRANCH)
