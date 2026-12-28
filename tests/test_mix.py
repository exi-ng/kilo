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
from kilo.mix import BIND, CLIENT, CORE, DISCO, PUBSUB, SASL, SERVICE, _session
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
        self.fail = False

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
            result = "failure" if self.fail else "success"
            self.reply(f'<{result} xmlns="{SASL}"/>')
        elif tag == "close":
            self.reply(f'<close xmlns="{FRAMING}"/>')
        elif tag == "message":
            assert stanza.get("to") == ROOM
            assert stanza.findtext(f"{{{CLIENT}}}body") == "a < b & c"
            self.reply(f'<message xmlns="{CLIENT}" type="groupchat" from="{ROOM}/p" id="m">'
                       f'<body>a &lt; b &amp; c</body><mix xmlns="{CORE}"><nick>Agent</nick>'
                       f'<jid>{ACCOUNT}</jid><submission-id>{stanza.get("id")}</submission-id>'
                       '</mix></message>')
        else:
            token = stanza.get("id")
            target = stanza.get("to")
            action = stanza[0].tag
            sender = f' from="{target}"' if target else ""
            if action == f"{{{BIND}}}bind":
                payload = f'<bind xmlns="{BIND}"><jid>{ACCOUNT}/kilo-1</jid></bind>'
            elif action == f"{{{DISCO}}}query":
                assert target == SERVICE
                self.reply(f'<iq xmlns="{CLIENT}" type="result" from="other" id="{token}"/>')
                payload = f'<query xmlns="{DISCO}"><item jid="{ROOM}"/></query>'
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

    async def test_failed_login(self):
        peer = Peer()
        peer.fail = True
        with self.assertRaisesRegex(ProtocolError, "authentication failed"):
            async with _session(Connection(peer), ACCOUNT, "test", 2):
                self.fail("accepted failed login")
        self.assertEqual(peer.seen, ["open", "auth"])
