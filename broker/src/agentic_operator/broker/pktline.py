"""The parts of git's wire protocol the broker reads: a push's commands, the answer that
refuses them, and the code host's answer to one it forwarded (gitprotocol-pack(5),
gitprotocol-common(5)).

A push over smart HTTP is one ``POST .../git-receive-pack``. Its body begins with pkt-lines --
four hex digits of length, then that many bytes less four -- naming each ref update,
``<old> <new> <ref>``, the first carrying the client's capabilities after a NUL, and a flush
(``0000``). The push's options follow, when it asked for ``push-options``; then the pack. The
broker reads up to the flush, decides, and either forwards the whole body unchanged or answers
git itself, in the report-status git asked for: so a refused push reads ``! [remote rejected]
main -> main (not this issue's branch ...)``, not an HTTP error.

A push asks the code host for nothing but the push: GitLab acts on a push's options --
opening a merge request, setting it to merge itself, CI variables -- with the code host's
token. So the capabilities are read as strictly as git's client writes them, and only those
git uses to push are let through (``CAPABILITIES``).

What the code host answers a forwarded push is that report-status: ``unpack ok``, then ``ok
<ref>`` or ``ng <ref> <why>`` for each update -- inside side-band 1 when git asked for a
side-band. The broker reads it on its way back to git, which is how it knows a turn's push
moved the branch (``landed``), rather than taking the turn's word for it.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

from agentic_operator.broker import messages

FLUSH = b"0000"
# More than any push the runner makes, which updates one ref: what a push's commands may take.
COMMANDS_LIMIT = 64 * 1024
# What a push may ask of the code host, word for word: what git's push writes (send-pack.c),
# and nothing that has the code host act on more than its ref updates -- ``push-options`` least
# of all. Closed to what git or the code host add later, until it is read and allowed here.
# Word for word, because receive-pack reads a word its own way: it takes ``side-band-64k=1`` for
# ``side-band-64k``, and ignores ``side-band``, which git's push never writes -- and the broker
# must read the code host's answer in the shape it is sent.
CAPABILITIES = frozenset({"report-status", "report-status-v2", "side-band-64k", "quiet", "atomic"})
# And these, whatever their value: who is pushing, in which object format, in which session.
_VALUED = frozenset({"agent", "object-format", "session-id"})
# The capabilities as git's client writes them: a space, then printable words one space apart
# (a client that leaves out the first space is read too). git's receive-pack reads more loosely
# -- a tab or a CR between words, a list a second NUL cuts short -- and what it reads as two
# words must not be read here as one.
_WRITTEN = re.compile(rb" ?[\x21-\x7e]+(?: [\x21-\x7e]+)*")
# The data a side-band packet carries: a pkt-line's largest payload, less the band byte.
_SIDE_BAND_64K = 65515
_SIDE_BAND = 995


class Malformed(Exception):
    """The request is not a push the broker can read."""


@dataclass(frozen=True)
class Command:
    old: str
    new: str
    ref: str

    @property
    def deletes(self) -> bool:
        return set(self.new) == {"0"}


@dataclass(frozen=True)
class Push:
    commands: list[Command]
    capabilities: frozenset[str]

    @property
    def reports(self) -> bool:
        """Whether the client asked to be told how each ref went. Every git does; a client that
        did not would read any answer at all as success, so it is not answered with one."""
        return bool({"report-status", "report-status-v2"} & self.capabilities)


class Reader:
    """A request body, read a pkt-line at a time, that can be replayed whole afterwards."""

    def __init__(self, chunks: AsyncIterator[bytes]) -> None:
        self._chunks = chunks
        self._buffer = bytearray()
        self._read = bytearray()

    async def _fill(self, size: int) -> None:
        while len(self._buffer) < size:
            try:
                chunk = await self._chunks.__anext__()
            except StopAsyncIteration as exc:
                raise Malformed("the request ended inside its commands") from exc
            self._buffer += chunk

    def _take(self, size: int) -> bytes:
        taken = bytes(self._buffer[:size])
        del self._buffer[:size]
        self._read += taken
        if len(self._read) > COMMANDS_LIMIT:
            raise Malformed(f"the push's commands take more than {COMMANDS_LIMIT} bytes")
        return taken

    async def packet(self) -> bytes | None:
        """The next pkt-line's payload; None for a flush."""
        await self._fill(4)
        try:
            length = int(bytes(self._buffer[:4]), 16)
        except ValueError as exc:
            raise Malformed("not a pkt-line") from exc
        if length == 0:
            self._take(4)
            return None
        if length < 4:  # delim and response-end belong to protocol v2, which push does not use
            raise Malformed(f"pkt-line length {length}")
        await self._fill(length)
        return self._take(length)[4:]

    async def replay(self) -> AsyncIterator[bytes]:
        """The whole body: what was read, then the rest as it arrives."""
        if self._read:
            yield bytes(self._read)
        if self._buffer:
            yield bytes(self._buffer)
        async for chunk in self._chunks:
            yield chunk

    async def drain(self) -> None:
        """Read the rest and drop it, so the client, still sending, is answered."""
        async for _ in self._chunks:
            pass


async def read_push(reader: Reader) -> Push:
    """A push's commands and the client's capabilities: everything before its options and its
    pack."""
    commands: list[Command] = []
    capabilities: frozenset[str] = frozenset()
    while (packet := await reader.packet()) is not None:
        line = packet.rstrip(b"\n")
        if line.startswith(b"shallow "):
            continue
        if line.startswith(b"push-cert"):
            # A signed push names its commands inside the certificate; the runner never signs.
            raise Malformed("a signed push")
        line, listing, listed = line.partition(b"\0")
        if listing and commands:
            # git's receive-pack reads capabilities on any command; git writes them on the first.
            raise Malformed("capabilities on a later command")
        if listed and not _WRITTEN.fullmatch(listed):
            raise Malformed("capabilities git would not write")
        if listed:
            capabilities = frozenset(listed.decode().split())
        parts = line.decode(errors="replace").split(" ")
        if len(parts) != 3 or not all(_oid(part) for part in parts[:2]):
            raise Malformed("not a ref update")
        commands.append(Command(*parts))
    return Push(commands, capabilities)


def refusals(push: Push, branch: str) -> list[tuple[str, str]]:
    """Each ref of ``push`` with why it is refused, when any one is; nothing when all may go.

    A turn may update its conversation's branch -- create it, move it, force it -- and nothing
    else: no other branch, no tag, no other ref, and not the branch's deletion. One refused ref
    refuses the push: a push is all of one turn's work, and half of it is never what was meant.
    A push that asks for a capability beyond ``CAPABILITIES`` is refused whole, by its name.
    """
    allowed = f"refs/heads/{branch}"
    why: dict[str, str] = {}
    for command in push.commands:
        if command.ref != allowed:
            why[command.ref] = messages.not_this_branch(branch)
        elif command.deletes:
            why[command.ref] = messages.no_deleting(branch)
    asked = beyond(push)
    if not why and not asked:
        return []
    rest = messages.beyond_the_push(", ".join(asked)) if asked else messages.with_the_rest()
    return [(c.ref, why.get(c.ref, rest)) for c in push.commands]


def beyond(push: Push) -> list[str]:
    """The capabilities ``push`` asks for beyond what git's push writes, word for word."""
    return sorted(word for word in push.capabilities
                  if word not in CAPABILITIES and word.partition("=")[0] not in _VALUED)


def refusal(push: Push, refused: list[tuple[str, str]]) -> bytes:
    """The answer to a refused push, as receive-pack would give it: unpacked, then each ref
    refused with its reason -- in the side-band git asked for, so git shows it."""
    report = _pkt(b"unpack ok\n") + b"".join(
        _pkt(f"ng {ref} {reason}\n".encode()) for ref, reason in refused) + FLUSH
    if "side-band-64k" in push.capabilities or "side-band" in push.capabilities:
        size = _SIDE_BAND_64K if "side-band-64k" in push.capabilities else _SIDE_BAND
        bands = b"".join(_pkt(b"\x01" + report[i:i + size]) for i in range(0, len(report), size))
        return bands + FLUSH
    return report


def landed(answer: bytes, push: Push, branch: str) -> str | None:
    """The commit the code host moved ``branch`` to, by its own report on ``push``: None when it
    did not take that update, or ``push`` asked for none. Raises ``Malformed`` for an answer
    that is no report-status.

    ``ok`` names the ref; the commit is the one the push asked for, unless the code host says
    it wrote another (report-status-v2's ``option`` lines, after the ``ok`` they amend)."""
    ref = f"refs/heads/{branch}"
    asked = {c.ref: c.new for c in push.commands if not c.deletes}
    report = _report(answer, push.capabilities)
    if report is None:
        return None
    lines = [p.rstrip(b"\n").decode(errors="replace") for p in _payloads(report)]
    if not lines or lines[0] != "unpack ok":
        return None
    moved: dict[str, str] = {}
    current: str | None = None
    for line in lines[1:]:
        verb, _, rest = line.partition(" ")
        if verb == "ok" and rest in asked:
            current, moved[rest] = rest, asked[rest]
        elif verb == "option" and current is not None:
            key, _, value = rest.partition(" ")
            if key == "refname":
                moved[value] = moved.pop(current)
                current = value
            elif key == "new-oid" and _oid(value):
                moved[current] = value
        else:
            current = None
    return moved.get(ref)


def _report(answer: bytes, capabilities: frozenset[str]) -> bytes | None:
    """The report-status inside ``answer``: band 1 put back together when the client asked for
    a side-band, the answer itself when it did not. None when the code host sent an error on
    band 3 instead: it did not take the push."""
    if not {"side-band-64k", "side-band"} & capabilities:
        return answer
    report = bytearray()
    for payload in _payloads(answer):
        band, data = payload[:1], payload[1:]
        if band == b"\x01":
            report += data
        elif band == b"\x03":
            return None
        elif band != b"\x02":  # progress, for the person at the terminal
            raise Malformed(f"side-band {band!r}")
    return bytes(report)


def _payloads(data: bytes) -> Iterator[bytes]:
    """Each pkt-line's payload in ``data``, up to its first flush."""
    at = 0
    while at < len(data):
        head = data[at:at + 4]
        if len(head) < 4 or not all(c in b"0123456789abcdef" for c in head.lower()):
            raise Malformed("not a pkt-line")
        length = int(head, 16)
        if length == 0:
            return
        if length < 4 or at + length > len(data):
            raise Malformed(f"pkt-line length {length}")
        yield data[at + 4:at + length]
        at += length
    raise Malformed("no flush")


def _pkt(payload: bytes) -> bytes:
    return b"%04x" % (len(payload) + 4) + payload


def _oid(text: str) -> bool:
    """A SHA-1 or SHA-256 object name, in lower-case hex."""
    return len(text) in (40, 64) and all(c in "0123456789abcdef" for c in text)
