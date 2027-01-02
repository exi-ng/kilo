"""Probe an experimental XMPP over EXI 2 WebSocket endpoint."""

import argparse
import asyncio
import sys
from xml.parsers.expat import ExpatError
from xml.sax.saxutils import quoteattr

try:
    import aiohttp
    from yarl import URL
except ModuleNotFoundError:
    if __name__ == "__main__":
        sys.exit("Install the optional client dependency with python3 -m pip install aiohttp")
    raise

from . import Unsupported, read_xml, write_xml
from .bits import BitReader
from .header import DOCUMENT, LENGTH, STREAM
from .names import QName
from .preview import StreamReader, StreamWriter

PROTOCOL = "xmpp-exi2"
SHARED = "xmpp-exi2-shared-v1"
FRAMING = "urn:ietf:params:xml:ns:xmpp-framing"
STREAMS = "http://etherx.jabber.org/streams"
OPEN = QName(FRAMING, "open")
FEATURES = QName(STREAMS, "features")
CLOSE = QName(FRAMING, "close")


class ProtocolError(Exception):
    """The peer did not follow the connection profile."""


class _Dictionary:
    """Bounded, directional seed for the next grammar-0 document."""

    namespaces = {"", "jabber:client", "urn:xmpp:mix:core:1", "urn:xmpp:ping",
                  "urn:xmpp:receipts", "http://jabber.org/protocol/chatstates",
                  "http://jabber.org/protocol/disco#items", "http://jabber.org/protocol/pubsub"}

    def __init__(self):
        self.names = {}
        self.values = {}

    @staticmethod
    def _remember(entries, key, value):
        entries.pop(key, None)
        entries[key] = value
        if len(entries) > 256:
            del entries[next(iter(entries))]

    def learn(self, events):
        if events[0].name not in (QName("jabber:client", "message"),
                                  QName("jabber:client", "presence"),
                                  QName("jabber:client", "iq")):
            return
        root = True
        for event in events[1:]:
            if event.kind not in ("NS", "AT"):
                root = False
            elif (root and event.kind == "AT" and not event.name.uri
                  and event.name.local in ("from", "to", "type")
                  and 0 < len(event.value) <= 64):
                self._remember(self.values, event.value, event.name)
        for event in events:
            if (event.kind in ("SE", "AT") and event.name.uri in self.namespaces
                    and len(event.name.local) <= 64):
                self._remember(self.names, event.name, None)

    def populate(self, tables):
        for uri, local in self.names:
            if uri not in tables.locals:
                tables.add_uri(uri)
            if local not in tables.locals[uri]:
                tables.locals[uri].append(local)
        for text, name in self.values.items():
            tables.add_value(name, text)


class Connection:
    """One EXI stream per direction. Each message contains one document."""

    def __init__(self, ws):
        self.ws = ws
        self._sending = asyncio.Lock()
        self.out = bytearray()
        self.writer = StreamWriter(self.out.extend)
        self.reader = StreamReader()
        self._failed = False

    def authenticated(self, mechanism):
        """Switch both directions once, immediately after SASL success."""
        if getattr(self.ws, "protocol", None) == SHARED and self.writer._seed is None:
            if mechanism != "SCRAM-SHA-256":
                raise ProtocolError("shared dictionaries require SCRAM-SHA-256")
            self.writer._seed = _Dictionary()
            self.reader._seed = _Dictionary()

    async def send(self, xml):
        try:
            events = read_xml(xml)
        except (ExpatError, UnicodeError) as error:
            raise ValueError("invalid XML 1.0 stanza") from error
        async with self._sending:
            if self._failed:
                raise ProtocolError("shared dictionary out of sync")
            self.writer.document(events)
            # The socket may accept the bytes before cancellation reaches us.
            data = bytes(self.out)
            self.out.clear()
            if self.writer._seed is None:
                return await self.ws.send_bytes(data)
            # A cancelled write leaves delivery uncertain. Require reconnect.
            self._failed = True
            await self.ws.send_bytes(data)
            self.writer._seed.learn(events)
            self._failed = False

    async def open(self, domain):
        await self.send(f'<open xmlns="{FRAMING}" to={quoteattr(domain)} '
                        'version="1.0" xml:lang="en"/>')
        opening = await self.receive(OPEN)
        attrs = {e.name.local: e.value for e in opening
                 if e.kind == "AT" and not e.name.uri}
        if attrs.get("version") != "1.0" or not attrs.get("id"):
            raise ProtocolError("server open requires version 1.0 and a stream id")
        if attrs.get("from", "").casefold() != domain.casefold():
            raise ProtocolError(f"expected server open from {domain}")
        features = await self.receive(FEATURES)
        return opening, features

    async def receive(self, expected=None):
        message = await self.ws.receive()
        if message.type == aiohttp.WSMsgType.ERROR:
            raise ProtocolError(f"WebSocket error: {message.data}")
        if message.type != aiohttp.WSMsgType.BINARY:
            kind = expected.local if expected else "stanza"
            raise ProtocolError(f"expected binary {kind}, got {message.type.name}")
        data = message.data
        # Limit the bootstrap profile to grammar 0, with an exact item length.
        item = DOCUMENT | LENGTH
        prefix = bytes([item] if self.reader.started else [STREAM, item])
        if not data.startswith(prefix):
            raise ProtocolError("wrong EXI version or document item")
        try:
            header = BitReader(data, 8 * len(prefix))
            # A message of at most 1 MiB needs at most three length octets.
            if all(b & 0x80 for b in data[len(prefix):len(prefix) + 3]):
                raise ProtocolError("invalid document length")
            size = header.uint()
            if size != len(data) - header.position // 8:
                raise ProtocolError("expected exactly one complete document item")
            docs = self.reader.feed(data)
        except (EOFError, ValueError, IndexError, KeyError, OverflowError,
                Unsupported) as error:
            raise ProtocolError(f"invalid EXI document: {error}") from error
        if len(docs) != 1:
            raise ProtocolError("expected one document per WebSocket message")
        events = docs[0].events
        if self.reader._seed is not None:
            self.reader._seed.learn(events)
        root = events[0].name
        if expected is not None and root != expected:
            raise ProtocolError(f"expected {expected}, got {root}")
        if root in (OPEN, CLOSE) and any(e.kind not in ("AT", "NS")
                                             for e in events[1:-1]):
            raise ProtocolError(f"{root.local} must be empty")
        return events


async def probe(url, domain=None, *, timeout=10, origin=None):
    """Return the server opening and features after a clean XMPP exchange."""
    endpoint = URL(url)
    if (endpoint.scheme not in ("ws", "wss") or not endpoint.host
            or endpoint.user is not None or endpoint.fragment):
        raise ValueError("expected a ws:// or wss:// URL without credentials or fragment")
    domain = domain or endpoint.host
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    async with asyncio.timeout(timeout), aiohttp.ClientSession() as session:
        async with session.ws_connect(endpoint, protocols=[PROTOCOL], origin=origin,
                                      compress=0, max_msg_size=1024 * 1024) as ws:
            if ws.protocol != PROTOCOL:
                raise ProtocolError(f"server did not select {PROTOCOL}")
            conn = Connection(ws)
            opening, features = await conn.open(domain)
            await conn.send(f'<close xmlns="{FRAMING}"/>')
            await conn.receive(CLOSE)
            conn.reader.finish()
            return opening, features


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="WebSocket endpoint, e.g. wss://example.org/xmpp")
    parser.add_argument("--domain", help="XMPP service domain (defaults to URL host)")
    parser.add_argument("--origin", help="HTTP Origin header, if required")
    parser.add_argument("--timeout", type=float, default=10, help="total seconds (default 10)")
    args = parser.parse_args()
    try:
        opening, features = asyncio.run(probe(**vars(args)))
    except TimeoutError:
        sys.exit("xmpp: connection exchange timed out")
    except (ProtocolError, aiohttp.ClientError, OSError, ValueError, ExpatError) as error:
        sys.exit(f"xmpp: {error}")
    print(write_xml(opening), end="")
    print(write_xml(features), end="")
    print(f"{PROTOCOL} connection opened and closed successfully", file=sys.stderr)


if __name__ == "__main__":
    main()
