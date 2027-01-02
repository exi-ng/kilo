"""Agent access to Cordance MIX over Swarm's binary XMPP WebSocket."""

import argparse
import asyncio
import base64
import getpass
import hmac
import json
import os
import sys
import uuid
from contextlib import asynccontextmanager
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

try:
    import aiohttp
except ModuleNotFoundError:
    if __name__ == "__main__":
        sys.exit("Install the optional client dependency with python3 -m pip install aiohttp")
    raise

from . import scram
from .xmpp import Connection, FRAMING, PROTOCOL, SHARED, ProtocolError

ENDPOINT = "wss://swarm.im/xmpp-websocket"
DOMAIN = "swarm.im"
SERVICE = "dev.swarm.im"
CLIENT = "jabber:client"
SASL = "urn:ietf:params:xml:ns:xmpp-sasl"
BIND = "urn:ietf:params:xml:ns:xmpp-bind"
DISCO = "http://jabber.org/protocol/disco#items"
CORE = "urn:xmpp:mix:core:1"
PUBSUB = "http://jabber.org/protocol/pubsub"
NODES = "urn:xmpp:mix:nodes:"


def _xml(events):
    """Build a namespace-aware stanza directly from decoded EXI events."""
    stack = []
    for event in events:
        if event.kind in ("SE", "AT"):
            uri, local = event.name
            tag = f"{{{uri}}}{local}" if uri else local
        if event.kind == "SE":
            node = ET.Element(tag)
            if stack:
                stack[-1].append(node)
            stack.append(node)
        elif event.kind == "AT":
            stack[-1].set(tag, event.value)
        elif event.kind == "CH":
            node = stack[-1]
            if len(node):
                node[-1].tail = (node[-1].tail or "") + event.value
            else:
                node.text = (node.text or "") + event.value
        elif event.kind == "EE":
            root = stack.pop()
    return root


def _channel(name):
    local = name.lower().removesuffix("@" + SERVICE)
    if not local or any(c in local for c in "@/") or any(c.isspace() for c in local):
        raise ValueError(f"expected a channel name or bare channel JID on {SERVICE}")
    return f"{local}@{SERVICE}"


def _message(stanza, channel):
    mix = stanza.find(f"{{{CORE}}}mix")
    return dict(channel=channel, id=stanza.get("id"),
                jid=mix.findtext(f"{{{CORE}}}jid") if mix is not None else None,
                nick=mix.findtext(f"{{{CORE}}}nick") if mix is not None else None,
                body=stanza.findtext(f"{{{CLIENT}}}body"))


# RFC 6120 section 8.3.3. Anything else from the server is reported as unknown.
CONDITIONS = frozenset("""
    bad-request conflict feature-not-implemented forbidden gone internal-server-error
    item-not-found jid-malformed not-acceptable not-allowed not-authorized policy-violation
    recipient-unavailable redirect registration-required remote-server-not-found
    remote-server-timeout resource-constraint service-unavailable subscription-required
    undefined-condition unexpected-request""".split())


class RequestError(ProtocolError):
    """A stanza error that leaves the session usable."""

    def __init__(self, condition="unknown"):
        super().__init__(f"XMPP request failed: {condition}")
        self.condition = condition


def _error(stanza):
    error = stanza.find(f"{{{CLIENT}}}error")
    names = [] if error is None else [child.tag.split("}")[-1] for child in error]
    return RequestError(next((name for name in names if name in CONDITIONS), "unknown"))


class AuthenticationError(ProtocolError):
    """Credentials rejected by the server."""


class Mix:
    """An authenticated account. Use connect() to manage its lifetime."""

    def __init__(self, conn, timeout):
        self.conn = conn
        self.timeout = timeout
        self.pending = {}
        self.inbox = asyncio.Queue(maxsize=256)
        self.failure = None
        self.jid = None

    async def _request(self, target, kind, payload):
        if self.failure:
            raise self.failure
        token = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = (target, kind, future)
        to = f" to={quoteattr(target)}" if target else ""
        tag = "message" if kind == "groupchat" else "iq"
        try:
            async with asyncio.timeout(self.timeout):
                await self.conn.send(f'<{tag} xmlns="{CLIENT}" type="{kind}" id="{token}"'
                                     f'{to}>{payload}</{tag}>')
                return await future
        finally:
            self.pending.pop(token, None)

    async def _answer_iq(self, stanza):
        sender = stanza.get("from")
        to = f" to={quoteattr(sender)}" if sender else ""
        token = quoteattr(stanza.get("id", ""))
        if (stanza.get("type") == "get" and len(stanza) == 1
                and stanza[0].tag == "{urn:xmpp:ping}ping"):
            kind, payload = "result", ""
        else:
            kind = "error"
            payload = ('<error type="cancel">'
                       '<service-unavailable xmlns="urn:ietf:params:xml:ns:xmpp-stanzas"/>'
                       '</error>')
        await self.conn.send(f'<iq xmlns="{CLIENT}" type="{kind}" id={token}{to}>'
                             f'{payload}</iq>')

    async def _read(self):
        try:
            while True:
                stanza = _xml(await self.conn.receive())
                if stanza.tag == f"{{{FRAMING}}}close":
                    return
                if stanza.tag == "{http://etherx.jabber.org/streams}error":
                    raise ProtocolError("XMPP stream error")
                sender = stanza.get("from", "").split("/")[0].lower()
                token = stanza.get("id")
                kind = stanza.get("type")
                if stanza.tag == f"{{{CLIENT}}}iq" and kind in ("get", "set"):
                    await self._answer_iq(stanza)
                    continue
                message = stanza.tag == f"{{{CLIENT}}}message"
                if message and kind == "groupchat":
                    if not sender.endswith("@" + SERVICE):
                        continue
                    token = stanza.findtext(f"{{{CORE}}}mix/{{{CORE}}}submission-id")
                    if stanza.find(f"{{{CLIENT}}}body") is not None:
                        self.inbox.put_nowait(_message(stanza, sender))
                elif not (message and kind == "error" or
                          stanza.tag == f"{{{CLIENT}}}iq" and kind in ("result", "error")):
                    continue
                if token not in self.pending:
                    continue
                target, request, future = self.pending[token]
                if future.done() or message != (request == "groupchat"):
                    continue
                if sender != target and not (target is None and sender in ("", DOMAIN)):
                    continue
                if kind == "error":
                    future.set_exception(_error(stanza))
                else:
                    future.set_result(stanza)
        except asyncio.QueueFull:
            self.failure = ProtocolError("MIX inbox full")
            raise self.failure
        except Exception as error:
            self.failure = error
            raise
        finally:
            self.failure = self.failure or ProtocolError("XMPP stream closed")
            for _, _, future in self.pending.values():
                if not future.done():
                    future.set_exception(self.failure)
            if not self.inbox.full():
                self.inbox.put_nowait(None)

    async def keepalive(self):
        """Send an XEP-0199 ping to the account server."""
        await self._request(DOMAIN, "get", '<ping xmlns="urn:xmpp:ping"/>')

    async def channels(self):
        iq = await self._request(SERVICE, "get", f'<query xmlns="{DISCO}"/>')
        return [item.get("jid").lower() for item in iq.findall(f"{{{DISCO}}}query/{{{DISCO}}}item")
                if item.get("jid", "").lower().endswith("@" + SERVICE)]

    async def join(self, channel, nick):
        payload = (f'<join xmlns="{CORE}"><subscribe node="{NODES}messages"/>'
                   f'<subscribe node="{NODES}participants"/><nick>{escape(nick)}</nick></join>')
        iq = await self._request(_channel(channel), "set", payload)
        return iq.findtext(f"{{{CORE}}}join/{{{CORE}}}nick")

    async def leave(self, channel):
        await self._request(_channel(channel), "set", f'<leave xmlns="{CORE}"/>')

    async def _items(self, channel, node, limit=None):
        maximum = "" if limit is None else f' max_items="{limit}"'
        iq = await self._request(_channel(channel), "get",
                                 f'<pubsub xmlns="{PUBSUB}"><items node="{NODES}{node}"'
                                 f'{maximum}/></pubsub>')
        return [item[0] for item in iq.findall(
            f"{{{PUBSUB}}}pubsub/{{{PUBSUB}}}items/{{{PUBSUB}}}item") if len(item)]

    async def participants(self, channel):
        return [dict(jid=p.findtext(f"{{{CORE}}}jid"), nick=p.findtext(f"{{{CORE}}}nick"))
                for p in await self._items(channel, "participants")]

    async def history(self, channel, limit=20):
        if not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be 1 to 200")
        # Archived messages can retain the author's full JID in "from".
        room = _channel(channel)
        return [_message(m, room) for m in await self._items(room, "messages", limit)]

    async def send(self, channel, body):
        """Wait for the channel's submission-id echo. Never retry automatically."""
        if not body.strip():
            raise ValueError("empty message")
        echo = await self._request(_channel(channel), "groupchat",
                                   f"<body>{escape(body)}</body>")
        return echo.get("id")

    async def receive(self):
        if self.failure and self.inbox.empty():
            raise self.failure
        message = await self.inbox.get()
        if message is None:
            raise self.failure
        return message


async def _sasl_reply(conn):
    reply = _xml(await conn.receive())
    if reply.find(f"{{{SASL}}}temporary-auth-failure") is not None:
        raise ProtocolError("login service unavailable")
    if reply.tag not in (f"{{{SASL}}}challenge", f"{{{SASL}}}success") or len(reply):
        raise AuthenticationError("authentication failed")
    return reply


async def _authenticate(conn, offered, user, password):
    if "SCRAM-SHA-256" in offered:
        mechanism = "SCRAM-SHA-256"
        try:
            bare = scram.first(user, password)
            data = base64.b64encode(b"n,," + bare).decode()
            await conn.send(f'<auth xmlns="{SASL}" mechanism="{mechanism}">{data}</auth>')
            reply = await _sasl_reply(conn)
            if reply.tag != f"{{{SASL}}}challenge" or len(reply.text or "") > 8192:
                raise AuthenticationError("expected SCRAM challenge")
            challenge = base64.b64decode(reply.text or "", validate=True)
            final, expected = await asyncio.to_thread(scram.proof, bare, password, challenge)
            data = base64.b64encode(final).decode()
            await conn.send(f'<response xmlns="{SASL}">{data}</response>')
            reply = await _sasl_reply(conn)
            verifier = base64.b64decode(reply.text or "", validate=True)
            if not hmac.compare_digest(verifier, expected):
                raise AuthenticationError("invalid SCRAM server signature")
            if reply.tag == f"{{{SASL}}}challenge":
                await conn.send(f'<response xmlns="{SASL}"/>')
                reply = await _sasl_reply(conn)
                if reply.text:
                    raise AuthenticationError("unexpected SCRAM data")
        except ValueError:
            raise AuthenticationError("invalid SCRAM exchange or unsupported credentials") from None
    elif getattr(conn.ws, "protocol", None) == SHARED:
        raise AuthenticationError("shared dictionaries require SCRAM-SHA-256")
    elif "PLAIN" in offered:
        mechanism = "PLAIN"
        data = base64.b64encode(f"\0{user}\0{password}".encode()).decode()
        await conn.send(f'<auth xmlns="{SASL}" mechanism="PLAIN">{data}</auth>')
        reply = await _sasl_reply(conn)
    else:
        raise AuthenticationError("no supported SASL mechanism")
    if reply.tag != f"{{{SASL}}}success":
        raise AuthenticationError("authentication failed")
    conn.authenticated(mechanism)


@asynccontextmanager
async def _session(conn, jid, password, timeout, resource="kilo"):
    jid = jid.lower()
    user, _, domain = jid.partition("@")
    if not user or domain != DOMAIN or not password or "\0" in user + password:
        raise ValueError(f"expected an account@{DOMAIN} and a password")
    async with asyncio.timeout(timeout):
        _, features = await conn.open(domain)
        mechanisms = _xml(features).findall(f"{{{SASL}}}mechanisms/{{{SASL}}}mechanism")
        await _authenticate(conn, {m.text for m in mechanisms}, user, password)
        _, features = await conn.open(domain)
        if _xml(features).find(f"{{{BIND}}}bind") is None:
            raise ProtocolError("missing resource binding")
    client = Mix(conn, timeout)
    reader = asyncio.create_task(client._read())
    try:
        reply = await client._request(None, "set",
                                      f'<bind xmlns="{BIND}"><resource>{escape(resource)}</resource></bind>')
        client.jid = reply.findtext(f"{{{BIND}}}bind/{{{BIND}}}jid")
        bare, _, resource = (client.jid or "").partition("/")
        if bare.lower() != jid or not resource:
            raise ProtocolError("unexpected bound JID")
        yield client
        async with asyncio.timeout(timeout):
            await conn.send(f'<close xmlns="{FRAMING}"/>')
            await reader
            conn.reader.finish()
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


async def _no_redirect(*args):
    raise ProtocolError("refusing redirect of authenticated WebSocket")


@asynccontextmanager
async def connect(jid, password, *, timeout=20, resource="kilo"):
    """Connect only to the verified Swarm WSS endpoint."""
    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(_no_redirect)
    async with aiohttp.ClientSession(trace_configs=[trace]) as session:
        async with asyncio.timeout(timeout):
            ws = await session.ws_connect(ENDPOINT, protocols=[SHARED, PROTOCOL], compress=0,
                                          max_msg_size=1024 * 1024)
        async with ws:
            if ws.protocol not in (SHARED, PROTOCOL):
                raise ProtocolError("server did not select an offered EXI protocol")
            async with _session(Connection(ws), jid, password, timeout, resource) as client:
                yield client


async def run(args, password):
    async with connect(args.jid, password) as client:
        if args.command == "listen":
            while True:
                print(json.dumps(await client.receive()), flush=True)
        params = [args.channel] if hasattr(args, "channel") else []
        if args.command == "send":
            params.append(args.body)
        elif args.command == "join":
            params.append(args.nick)
        elif args.command == "history":
            params.append(args.limit)
        result = await getattr(client, args.command)(*params)
        print(json.dumps(result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jid", default=os.environ.get("KILO_JID"))
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("channels", "join", "leave", "participants", "history", "send", "listen"):
        sub = commands.add_parser(action)
        if action not in ("channels", "listen"):
            sub.add_argument("channel")
        if action == "join":
            sub.add_argument("nick")
        elif action == "history":
            sub.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    if not args.jid:
        parser.error("set KILO_JID or supply --jid")
    password = os.environ.get("KILO_PASSWORD")
    if not password:
        if not sys.stdin.isatty():
            parser.error("provide KILO_PASSWORD through the environment for noninteractive use")
        password = getpass.getpass("Swarm password: ")
    if args.command == "send":
        args.body = sys.stdin.read()
        if not args.body.strip():
            parser.error("expected a message on standard input")
    try:
        asyncio.run(run(args, password))
    except TimeoutError:
        sys.exit("mix: timed out, check history before retrying a send")
    except (ProtocolError, aiohttp.ClientError, OSError, ValueError) as error:
        sys.exit(f"mix: {error}")


if __name__ == "__main__":
    main()
