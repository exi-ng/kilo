"""In-memory binary peer with no network or real credentials."""

import asyncio
import base64
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from xml.etree import ElementTree as ET

try:
    import aiohttp
except ModuleNotFoundError:
    raise unittest.SkipTest("install aiohttp for MIX tests")

from kilo import StreamReader, StreamWriter, read_xml, write_xml
from kilo.mix import (BIND, CLIENT, CORE, DISCO, PUBSUB, SASL, SERVICE, AuthenticationError,
                      _error, _session)
from kilo.xmpp import Connection, FRAMING, ProtocolError, STREAMS, SHARED, _Dictionary

ACCOUNT = "agent@swarm.im"
ROOM = "dev@dev.swarm.im"


# RFC 7677 section 3
NONCE = "rOprNGfwEbeRWgbNEkqO"
COMBINED = NONCE + "%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
CHALLENGE = f"r={COMBINED},s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096"
VERIFIER = "v=6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4="


class Peer:
    challenge = None
    verifier = VERIFIER
    extra_round = False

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
        events = read_xml(xml)
        self.writer.document(events)
        if self.writer._seed is not None:
            self.writer._seed.learn(events)
        self.queue.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.BINARY,
                                             data=bytes(self.data)))
        self.data.clear()

    async def receive(self):
        return await self.queue.get()

    async def send_bytes(self, data):
        doc, = self.reader.feed(data)
        if self.reader._seed is not None:
            self.reader._seed.learn(doc.events)
        stanza = ET.fromstring(write_xml(doc.events))
        tag = stanza.tag.split("}")[-1]
        self.seen.append(tag)
        if tag == "open":
            self.reply(f'<open xmlns="{FRAMING}" from="swarm.im" version="1.0" id="s"/>')
            auth = f'<mechanisms xmlns="{SASL}"><mechanism>PLAIN</mechanism></mechanisms>'
            if self.challenge:
                auth = auth.replace("</mechanisms>", "<mechanism>SCRAM-SHA-256</mechanism></mechanisms>")
            features = auth if len(self.seen) == 1 else f'<bind xmlns="{BIND}"/>'
            self.reply(f'<features xmlns="{STREAMS}">{features}</features>')
        elif tag == "auth" and self.challenge:
            assert stanza.get("mechanism") == "SCRAM-SHA-256"
            assert base64.b64decode(stanza.text).decode() == f"n,,n=user,r={NONCE}"
            data = base64.b64encode(self.challenge.encode()).decode()
            self.reply(f'<challenge xmlns="{SASL}">{data}</challenge>')
        elif tag == "response":
            if stanza.text:
                assert base64.b64decode(stanza.text).decode() == (
                    f"c=biws,r={COMBINED},p=dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")
                data = base64.b64encode(self.verifier.encode()).decode()
                if self.extra_round:
                    self.reply(f'<challenge xmlns="{SASL}">{data}</challenge>')
                    return
            else:
                assert self.extra_round
                data = ""
            self.reply(f'<success xmlns="{SASL}">{data}</success>')
            if getattr(self, "protocol", None) == SHARED:
                self.reader._seed = _Dictionary()
                self.writer._seed = _Dictionary()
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
    @patch("kilo.scram.secrets.token_urlsafe", return_value=NONCE)
    async def test_negotiated_session(self, nonce):
        peer = Peer()
        peer.protocol = SHARED
        peer.challenge = CHALLENGE
        peer.bound = "user@swarm.im/kilo"
        conn = Connection(peer)
        async with _session(conn, "user@swarm.im", "pencil", 2) as client:
            await client.keepalive()
            self.assertEqual(await client.channels(), [ROOM])
            self.assertEqual(list(conn.writer._seed.values), list(peer.reader._seed.values))
            self.assertEqual(list(conn.reader._seed.names), list(peer.writer._seed.names))

    @patch("kilo.scram.secrets.token_urlsafe", return_value=NONCE)
    async def test_legacy_prefers_scram_and_accepts_final_challenge(self, nonce):
        peer = Peer()
        peer.challenge = CHALLENGE
        peer.extra_round = True
        peer.bound = "user@swarm.im/kilo"
        conn = Connection(peer)
        async with _session(conn, "user@swarm.im", "pencil", 2):
            self.assertIsNone(conn.writer._seed)
            self.assertEqual(peer.seen.count("response"), 2)

    @patch("kilo.scram.secrets.token_urlsafe", return_value=NONCE)
    async def test_shared_auth_fails_closed(self, nonce):
        for challenge in (None, CHALLENGE.replace(NONCE, "wrong"),
                          CHALLENGE.replace("4096", "1"), CHALLENGE.replace("4096", "1000001"),
                          "malformed", CHALLENGE):
            with self.subTest(challenge=challenge):
                peer = Peer()
                peer.protocol = SHARED
                peer.challenge = challenge
                peer.verifier = "v=wrong"
                conn = Connection(peer)
                with self.assertRaises(AuthenticationError):
                    async with _session(conn, "user@swarm.im", "pencil", 2):
                        self.fail("unexpected login")
                self.assertEqual(peer.seen.count("auth"), int(bool(challenge)))
                self.assertIsNone(conn.writer._seed)
                self.assertIsNone(conn.reader._seed)
                with self.assertRaises(ProtocolError):
                    conn.authenticated("PLAIN")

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


class SharedTables(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.frames = []
        queue = asyncio.Queue()

        async def send(data):
            self.frames.append(data)
            queue.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=data))

        self.ws = SimpleNamespace(protocol=SHARED, send_bytes=send, receive=queue.get)
        self.tx = Connection(self.ws)
        self.rx = Connection(self.ws)

    async def exchange(self, xml):
        await self.tx.send(xml)
        events = await self.rx.receive()
        self.assertEqual([e[:3] for e in read_xml(xml) if e.kind != "NS"],
                         [e[:3] for e in events])
        return self.frames[-1]

    async def test_login_and_reuse(self):
        auth = f'<auth xmlns="{SASL}" mechanism="SCRAM-SHA-256">dummy</auth>'
        await self.exchange(auth)
        self.assertEqual(await self.exchange(auth), self.frames[0][1:])
        self.tx.authenticated("SCRAM-SHA-256")
        self.rx.authenticated("SCRAM-SHA-256")
        self.assertFalse(self.tx.writer._seed.values)
        msg = (f'<message xmlns="{CLIENT}" to="{ROOM}" type="groupchat" id="unique">'
               '<body>private</body><x xmlns="unknown" to="nested"/></message>')
        first = await self.exchange(msg)
        second = await self.exchange(msg)
        self.assertLess(len(second), len(first))
        self.assertEqual(set(self.tx.writer._seed.values), {ROOM, "groupchat"})
        self.assertFalse(self.tx.reader._seed.values)
        self.assertFalse(self.rx.writer._seed.names)
        for _ in range(260):
            self.assertEqual(await self.exchange(msg), second)

    async def test_bounded_churn(self):
        self.tx.authenticated("SCRAM-SHA-256")
        self.rx.authenticated("SCRAM-SHA-256")
        for i in range(265):
            await self.exchange(f'<iq xmlns="{CLIENT}" to="u{i}" type="get"><x{i}/></iq>')
        for seed in (self.tx.writer._seed, self.rx.reader._seed):
            self.assertEqual(len(seed.names), 256)
            self.assertEqual(len(seed.values), 256)
            self.assertNotIn("u0", seed.values)
            self.assertIn("get", seed.values)

    async def test_uncertain_delivery(self):
        self.tx.authenticated("SCRAM-SHA-256")
        async def cancelled(data):
            raise asyncio.CancelledError
        self.ws.send_bytes = cancelled
        with self.assertRaises(asyncio.CancelledError):
            await self.tx.send(f'<presence xmlns="{CLIENT}"/>')
        with self.assertRaises(ProtocolError):
            await self.tx.send(f'<presence xmlns="{CLIENT}"/>')
