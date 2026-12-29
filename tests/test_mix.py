"""In-memory binary peer with no network or real credentials."""

import asyncio
import base64
import unittest
from types import SimpleNamespace
from xml.etree import ElementTree as ET

try:
    import aiohttp
except ModuleNotFoundError:
    raise unittest.SkipTest("install aiohttp for MIX tests")

from kilo import StreamReader, StreamWriter, read_xml, write_xml
from kilo.mix import (BIND, CLIENT, CORE, DISCO, PUBSUB, SASL, SERVICE, AuthenticationError,
                      _error, _session)
from kilo.xmpp import Connection, FRAMING, ProtocolError, STREAMS

ACCOUNT = "agent@swarm.im"
ROOM = "dev@dev.swarm.im"


class Peer:
    def __init__(self):
        self.reader = StreamReader()
        self.data = bytearray()
        self.writer = StreamWriter(self.data.extend)
        self.queue = asyncio.Queue()
        self.seen = []
        self.failure = None
        self.bound = ACCOUNT + "/kilo-1"
        self.answers = asyncio.Queue()

    def reply(self, xml):
        self.writer.document(read_xml(xml))
        self.queue.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.BINARY,
                                             data=bytes(self.data)))
        self.data.clear()

    async def receive(self):
        return await self.queue.get()

    async def send_bytes(self, data):
        doc, = self.reader.feed(data)
        stanza = ET.fromstring(write_xml(doc.events))
        tag = stanza.tag.split("}")[-1]
        self.seen.append(tag)
        if tag == "open":
            self.reply(f'<open xmlns="{FRAMING}" from="swarm.im" version="1.0" id="s"/>')
            auth = f'<mechanisms xmlns="{SASL}"><mechanism>PLAIN</mechanism></mechanisms>'
            features = auth if len(self.seen) == 1 else f'<bind xmlns="{BIND}"/>'
            self.reply(f'<features xmlns="{STREAMS}">{features}</features>')
        elif tag == "auth":
            assert base64.b64decode(stanza.text) == b"\0agent\0test"
            if self.failure:
                self.reply(f'<failure xmlns="{SASL}"><{self.failure}/></failure>')
            else:
                self.reply(f'<success xmlns="{SASL}"/>')
        elif tag == "close":
            self.reply(f'<close xmlns="{FRAMING}"/>')
        elif tag == "message":
            assert stanza.get("to") == ROOM
            assert stanza.findtext(f"{{{CLIENT}}}body") == "a < b & c"
            self.reply(f'<message xmlns="{CLIENT}" type="groupchat" from="{ROOM}/p" id="m">'
                       f'<body>a &lt; b &amp; c</body><mix xmlns="{CORE}"><nick>Agent</nick>'
                       f'<jid>{ACCOUNT}</jid><submission-id>{stanza.get("id")}</submission-id>'
                       '</mix></message>')
        elif tag == "iq" and stanza.get("type") in ("result", "error"):
            self.answers.put_nowait(stanza)
        else:
            token = stanza.get("id")
            target = stanza.get("to")
            action = stanza[0].tag
            sender = f' from="{target}"' if target else ""
            if action == f"{{{BIND}}}bind":
                self.resource = stanza[0].findtext(f"{{{BIND}}}resource")
                payload = f'<bind xmlns="{BIND}"><jid>{self.bound}</jid></bind>'
            elif action == f"{{{DISCO}}}query":
                assert target == SERVICE
                self.reply(f'<iq xmlns="{CLIENT}" type="result" from="other" id="{token}"/>')
                payload = f'<query xmlns="{DISCO}"><item jid="{ROOM}"/></query>'
            elif action == "{urn:xmpp:ping}ping":
                assert target == "swarm.im"
                assert stanza.get("type") == "get"
                payload = ""
            elif target != ROOM:
                self.reply(f'<iq xmlns="{CLIENT}" type="error" id="{token}"{sender}>'
                           '<error><forbidden xmlns="urn:ietf:params:xml:ns:xmpp-stanzas"/>'
                           '</error></iq>')
                return
            elif action == f"{{{CORE}}}join":
                payload = f'<join xmlns="{CORE}"><nick>Agent</nick></join>'
            elif action == f"{{{PUBSUB}}}pubsub":
                if stanza[0][0].get("node").endswith(":participants"):
                    content = f'<participant xmlns="{CORE}"><nick>Agent</nick></participant>'
                else:
                    content = f'<message xmlns="{CLIENT}" from="{ACCOUNT}/kilo"><body>hi</body></message>'
                payload = f'<pubsub xmlns="{PUBSUB}"><items><item>{content}</item></items></pubsub>'
            else:
                assert action == f"{{{CORE}}}leave"
                payload = f'<leave xmlns="{CORE}"/>'
            self.reply(f'<iq xmlns="{CLIENT}" type="result" id="{token}"{sender}>{payload}</iq>')


class Agent(unittest.IsolatedAsyncioTestCase):
    async def test_receiver_binding_and_keepalive(self):
        peer = Peer()
        async with _session(Connection(peer), ACCOUNT, "test", 2, "kilo-inbox") as client:
            self.assertEqual(peer.resource, "kilo-inbox")
            await client.keepalive()
            self.assertEqual(await client.channels(), [ROOM])

    async def test_exchange(self):
        peer = Peer()
        async with _session(Connection(peer), ACCOUNT, "test", 2) as client:
            self.assertEqual(client.jid, ACCOUNT + "/kilo-1")
            self.assertEqual(await client.channels(), [ROOM])
            self.assertEqual(await client.join("dev", "Agent"), "Agent")
            self.assertEqual((await client.participants(ROOM))[0]["nick"], "Agent")
            entry, = await client.history("dev")
            self.assertEqual(entry["body"], "hi")
            self.assertEqual(entry["channel"], ROOM)
            token, msg = await asyncio.gather(client.send("dev", "a < b & c"), client.receive())
            self.assertEqual(token, msg["id"])
            self.assertEqual(msg["jid"], ACCOUNT)
            with self.assertRaisesRegex(ProtocolError, "forbidden"):
                await client.join("private", "Agent")
            with self.assertRaises(ValueError):
                await client.send("room@other.example", "no")
            await client.leave("dev")
        self.assertEqual(peer.seen[:4], ["open", "auth", "open", "iq"])
        self.assertEqual(peer.seen[-1], "close")
        peer.reader.finish()

    async def test_mixed_case(self):
        peer = Peer()
        peer.bound = "AGENT@Swarm.im/CaseMatters"
        async with _session(Connection(peer), "Agent@SWARM.IM", "test", 2) as client:
            self.assertEqual(client.jid, peer.bound)
            self.assertEqual(await client.join("Dev", "Agent"), "Agent")
            self.assertEqual(await client.send("DEV@DEV.SWARM.IM", "a < b & c"), "m")
            self.assertEqual((await client.receive())["channel"], ROOM)
            await client.leave("DeV")
        peer = Peer()
        peer.bound = "different@swarm.im/resource"
        with self.assertRaisesRegex(ProtocolError, "unexpected bound"):
            async with _session(Connection(peer), ACCOUNT, "test", 2):
                self.fail("accepted another account")

    async def test_incoming_iq(self):
        peer = Peer()
        async with _session(Connection(peer), ACCOUNT, "test", 2) as client:
            for kind, ns, expected in (("get", "urn:xmpp:ping", "result"),
                                       ("set", "urn:xmpp:ping", "error"),
                                       ("get", "urn:unknown", "error")):
                peer.reply(f'<iq xmlns="{CLIENT}" type="{kind}" id="a&amp;b" '
                           f'from="peer@swarm.im/Res"><ping xmlns="{ns}"/></iq>')
                reply = await asyncio.wait_for(peer.answers.get(), 1)
                self.assertEqual(reply.get("to"), "peer@swarm.im/Res")
                self.assertEqual(reply.get("id"), "a&b")
                self.assertEqual(reply.get("type"), expected)
                if expected == "error":
                    self.assertEqual(reply[0].get("type"), "cancel")
                    self.assertEqual(reply[0][0].tag,
                                     "{urn:ietf:params:xml:ns:xmpp-stanzas}service-unavailable")
                else:
                    self.assertEqual(len(reply), 0)
            peer.reply(f'<iq xmlns="{CLIENT}" type="get" id="s"><ping xmlns="urn:xmpp:ping"/></iq>')
            self.assertIsNone((await asyncio.wait_for(peer.answers.get(), 1)).get("to"))
            self.assertEqual(await client.channels(), [ROOM])
            self.assertTrue(peer.answers.empty())

    async def test_invalid_message(self):
        peer = Peer()
        async with _session(Connection(peer), ACCOUNT, "test", 2) as client:
            with self.assertRaisesRegex(ValueError, "XML 1.0"):
                await client.send("dev", "coloured\x1b[0m")
            self.assertNotIn("message", peer.seen)
            self.assertFalse(client.pending)
            self.assertEqual(await client.channels(), [ROOM])

    async def test_failed_login(self):
        for failure, error, text in (
                ("not-authorized", AuthenticationError, "authentication failed"),
                ("temporary-auth-failure", ProtocolError, "login service unavailable")):
            with self.subTest(failure):
                peer = Peer()
                peer.failure = failure
                with self.assertRaisesRegex(ProtocolError, text) as caught:
                    async with _session(Connection(peer), ACCOUNT, "test", 2):
                        self.fail("accepted failed login")
                # The receiver retries unless this is an AuthenticationError.
                self.assertIs(type(caught.exception), error)
                self.assertEqual(peer.seen, ["open", "auth"])

class Backpressure(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sent = asyncio.Queue()
        self.release = asyncio.Event()

        async def send_bytes(data):
            self.sent.put_nowait(data)
            await self.release.wait()

        self.conn = Connection(SimpleNamespace(send_bytes=send_bytes))
        self.reader = StreamReader()

    def check_packet(self, name):
        doc, = self.reader.feed(self.sent.get_nowait())
        self.assertEqual(doc.events[0].name.local, name)

    async def test_overlapping_writes(self):
        first = asyncio.create_task(self.conn.send("<first/>"))
        await asyncio.sleep(0)
        self.check_packet("first")
        second = asyncio.create_task(self.conn.send("<second/>"))
        await asyncio.sleep(0)
        self.release.set()
        await asyncio.gather(first, second)
        self.check_packet("second")
        self.reader.finish()

    async def test_cancel_after_write(self):
        first = asyncio.create_task(self.conn.send("<first/>"))
        await asyncio.sleep(0)
        self.check_packet("first")
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.release.set()
        await self.conn.send("<second/>")
        self.check_packet("second")
        self.reader.finish()


class ErrorTests(unittest.TestCase):
    def test_condition(self):
        ns = 'xmlns="urn:ietf:params:xml:ns:xmpp-stanzas"'
        for body, condition in [
                (f"<error><item-not-found {ns}/></error>", "item-not-found"),
                (f"<error><text {ns}>private</text><forbidden {ns}/></error>", "forbidden"),
                (f"<error><invented-name {ns}/></error>", "unknown"),
                ("<error/>", "unknown"), ("", "unknown")]:
            with self.subTest(body=body):
                error = _error(ET.fromstring(f'<iq xmlns="{CLIENT}">{body}</iq>'))
                self.assertEqual(error.condition, condition)
                self.assertEqual(str(error), f"XMPP request failed: {condition}")
