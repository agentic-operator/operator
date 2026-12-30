"""The broker's web-fetch proxy (release 3): the one way out of a runner's pod to the web.

Claude Code's WebFetch runs in the pod, and the pod reaches nothing but the model gateway and the
broker. So the CLI is pointed at this CONNECT proxy, with the pod's token as its password, and the
proxy opens a tunnel only to a host the chart lists (``broker.fetchHosts``), on 443, at a public
address. TLS stays end to end: the proxy sees the host, never the page.

Over real sockets: the proxy, and an echo server standing in for the fetched host; the names are
resolved and the token reviewed by fakes, so a test can say what a name resolves to.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from agentic_operator.broker import fetch
from agentic_operator.broker.identity import Refused

NS = "agentic-system"
PUBLIC = "151.101.0.223"
TOKEN = "the-pods-token"

DNS = {
    "docs.python.org": [PUBLIC],
    "a.example.com": [PUBLIC],
    "rebinds.example.com": [PUBLIC, "10.0.0.5"],
    "inside.example.com": ["10.43.0.1"],
    "loopback.example.com": ["127.0.0.1"],
    "metadata.example.com": ["169.254.169.254"],
    "v6inside.example.com": ["fd00::1"],
    "mapped.example.com": ["::ffff:10.0.0.1"],
    "empty.example.com": [],
}
LISTED = "docs.python.org, *.example.com, 151.101.0.224, 10.0.0.9"


def _review(token: str, namespace: str) -> Any:
    if token == TOKEN:
        return SimpleNamespace(conversation="acme-issue-7", turn=3)
    if token == "old-turn":
        raise Refused(403, "turn-over", "a finished turn's pod")
    raise Refused(403, "token-refused", "not authenticated")


class _World:
    def __init__(self) -> None:
        self.connected: list[tuple[str, int]] = []
        self.resolved: list[str] = []

    def resolve(self, host: str) -> list[str]:
        self.resolved.append(host)
        if host in DNS:
            return DNS[host]
        return [host]  # an IP literal resolves to itself

    async def connect(self, address: str, port: int) -> tuple[asyncio.StreamReader,
                                                               asyncio.StreamWriter]:
        self.connected.append((address, port))
        return await asyncio.open_connection("127.0.0.1", self.echo_port)


async def _echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(1024):
        writer.write(b"echo:" + data)
        await writer.drain()
    writer.close()


def _run(test: Callable[[_World, int], Awaitable[None]], listed: str = LISTED) -> _World:
    world = _World()

    async def _main() -> None:
        echo = await asyncio.start_server(_echo, "127.0.0.1", 0)
        world.echo_port = echo.sockets[0].getsockname()[1]
        proxy = await fetch.serve("127.0.0.1", 0, hosts=fetch.FetchHosts.parse(listed),
                                  namespace=NS, resolve=world.resolve, connect=world.connect,
                                  review=_review)
        port = proxy.sockets[0].getsockname()[1]
        try:
            await asyncio.wait_for(test(world, port), 10)
        finally:
            proxy.close()
            echo.close()

    asyncio.run(_main())
    return world


def _auth(token: str = TOKEN) -> str:
    return "Proxy-Authorization: Basic " + base64.b64encode(f"agent:{token}".encode()).decode()


async def _ask(port: int, head: str) -> tuple[bytes, asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(head.encode())
    await writer.drain()
    answer = await reader.readuntil(b"\r\n\r\n")
    return answer, reader, writer


def _connect(target: str, *headers: str) -> str:
    return "\r\n".join([f"CONNECT {target} HTTP/1.1", f"Host: {target}", *headers, "", ""])


def _status(answer: bytes) -> int:
    return int(answer.split(b" ", 2)[1])


def test_a_listed_host_is_tunnelled_both_ways():
    async def test(world: _World, port: int) -> None:
        answer, reader, writer = await _ask(port, _connect("docs.python.org:443", _auth()))
        assert answer.startswith(b"HTTP/1.1 200 ")
        writer.write(b"tls hello")
        await writer.drain()
        assert await reader.readexactly(len(b"echo:tls hello")) == b"echo:tls hello"
        writer.close()

    world = _run(test)
    assert world.connected == [(PUBLIC, 443)]


async def _refused(port: int, head: str) -> tuple[int, bytes]:
    """The refusal: its status, and its whole answer, the one word in its body included."""
    answer, reader, writer = await _ask(port, head)
    answer += await reader.read()
    writer.close()
    return _status(answer), answer


def _expect(head: str, status: int, listed: str = LISTED) -> tuple[_World, bytes]:
    got: dict[str, Any] = {}

    async def test(world: _World, port: int) -> None:
        got["status"], got["answer"] = await _refused(port, head)

    world = _run(test, listed)
    assert got["status"] == status, got["answer"]
    assert world.connected == [], "a refused request opened a connection"
    return world, got["answer"]


def test_no_credentials_is_407():
    _, answer = _expect(_connect("docs.python.org:443"), 407)
    assert b"Proxy-Authenticate: Basic" in answer


def test_a_token_the_broker_refuses_is_407():
    _expect(_connect("docs.python.org:443", _auth("someone-elses")), 407)


def test_a_pod_whose_turn_is_over_is_403():
    _expect(_connect("docs.python.org:443", _auth("old-turn")), 403)


def test_an_unlisted_host_is_403():
    world, answer = _expect(_connect("github.com:443", _auth()), 403)
    assert b"host-not-listed" in answer
    assert world.resolved == [], "an unlisted host is never looked up"


def test_a_port_other_than_443_is_403():
    _expect(_connect("docs.python.org:22", _auth()), 403)


@pytest.mark.parametrize("host", ["rebinds.example.com", "inside.example.com",
                                  "loopback.example.com", "metadata.example.com",
                                  "v6inside.example.com", "mapped.example.com"])
def test_a_name_resolving_to_any_private_address_is_403(host: str):
    """Every address must be public, or a name that answers public once and private the next
    time (DNS rebinding) reaches the cluster."""
    _, answer = _expect(_connect(f"{host}:443", _auth()), 403)
    assert b"not-public" in answer


def test_a_name_that_resolves_to_nothing_is_403():
    _, answer = _expect(_connect("empty.example.com:443", _auth()), 403)
    assert b"not-public" in answer


def test_a_private_ip_literal_is_403():
    _expect(_connect("10.0.0.9:443", _auth()), 403)


def test_a_public_ip_literal_listed_is_tunnelled():
    async def test(world: _World, port: int) -> None:
        answer, _, writer = await _ask(port, _connect("151.101.0.224:443", _auth()))
        assert answer.startswith(b"HTTP/1.1 200 ")
        writer.close()

    assert _run(test).connected == [("151.101.0.224", 443)]


def test_the_vetted_address_is_the_one_connected():
    """Looked up once: the address checked is the address dialled, so a second answer cannot
    differ from the one vetted."""
    async def test(world: _World, port: int) -> None:
        answer, _, writer = await _ask(port, _connect("a.example.com:443", _auth()))
        assert answer.startswith(b"HTTP/1.1 200 ")
        writer.close()

    world = _run(test)
    assert world.resolved == ["a.example.com"]
    assert world.connected == [(PUBLIC, 443)]


def test_a_method_other_than_connect_is_405():
    _expect("GET http://docs.python.org/ HTTP/1.1\r\nHost: docs.python.org\r\n"
            f"{_auth()}\r\n\r\n", 405)


def test_a_head_over_8_KiB_is_400():
    _expect(_connect("docs.python.org:443", _auth(), "X-Pad: " + "a" * 9000), 400)


def test_a_malformed_request_line_is_400():
    _expect("CONNECT\r\n\r\n", 400)


def test_a_head_never_finished_is_closed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fetch, "HEAD_SECONDS", 0.2)

    async def test(world: _World, port: int) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"CONNECT docs.python.org:443 HTTP/1.1\r\n")
        await writer.drain()
        assert await reader.read() == b"", "a head never finished is closed, unanswered"
        writer.close()

    assert _run(test).connected == []


@pytest.mark.parametrize("host, allowed", [
    ("a.example.com", True), ("A.Example.COM.", True), ("deep.a.example.com", True),
    ("example.com", False), ("badexample.com", False), ("example.com.evil.net", False),
    ("docs.python.org", True), ("DOCS.PYTHON.ORG", True), ("x.docs.python.org", False),
    ("", False), (".", False),
])
def test_fetch_hosts_match(host: str, allowed: bool):
    assert fetch.FetchHosts.parse(LISTED).allows(host) is allowed


def test_an_empty_list_refuses_every_host():
    """The chart's default: no host is fetched until an admin lists one."""
    hosts = fetch.FetchHosts.parse("")
    assert not hosts.allows("docs.python.org")
    _expect(_connect("docs.python.org:443", _auth()), 403, listed="")


def test_the_token_is_never_logged(caplog: pytest.LogCaptureFixture):
    async def test(world: _World, port: int) -> None:
        for head in (_connect("docs.python.org:443", _auth()),
                     _connect("github.com:443", _auth()),
                     _connect("docs.python.org:443", _auth("someone-elses"))):
            answer, _, writer = await _ask(port, head)
            writer.close()

    with caplog.at_level(logging.INFO):
        _run(test)
    logged = "\n".join(f"{r.getMessage()} {r.__dict__.get('context')}" for r in caplog.records)
    assert "fetch" in logged
    assert TOKEN not in logged and "someone-elses" not in logged
    assert base64.b64encode(f"agent:{TOKEN}".encode()).decode() not in logged


def test_the_broker_starts_the_proxy_with_the_charts_hosts(monkeypatch: pytest.MonkeyPatch):
    """The trigger: the broker's own startup listens, with the hosts the chart gives it
    (FETCH_HOSTS). A proxy nothing starts would pass every test above."""
    import socket

    from fastapi.testclient import TestClient

    from agentic_operator.broker import main as broker
    from broker_world import Cluster, install

    install(monkeypatch, Cluster())
    monkeypatch.setattr(broker.settings, "fetch_hosts", "docs.python.org, *.example.com")
    with TestClient(broker.app) as client:
        hosts = client.app.state.fetch_hosts
        assert hosts.allows("docs.python.org") and hosts.allows("a.example.com")
        assert not hosts.allows("github.com")
        port = client.app.state.fetch.sockets[0].getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.sendall(b"CONNECT docs.python.org:443 HTTP/1.1\r\n\r\n")
            assert conn.recv(64).startswith(b"HTTP/1.1 407 ")
