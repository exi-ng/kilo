"""Loopback tests with fixed binary messages for the experimental binding."""

import asyncio
import json
import sys
import unittest
from pathlib import Path

try:
    from aiohttp import web
except ModuleNotFoundError as error:
    if error.name != "aiohttp":
        raise
    raise unittest.SkipTest("install aiohttp for the XMPP probe tests")

from kilo.xmpp import ProtocolError, probe

WIRE = json.loads((Path(__file__).parent / "xmpp/connection.json").read_text())
OPEN, REPLY, FEATURES, CLOSE, CLOSED = [bytes.fromhex(v["hex"]) for v in WIRE]


class Probe(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.protocols = ["xmpp-exi2"]
        self.reply = REPLY
        self.features = FEATURES
        self.closed = CLOSED
        self.received = []
        app = web.Application()
        app.router.add_get("/xmpp", self.peer)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"ws://127.0.0.1:{runner.addresses[0][1]}/xmpp"

    async def peer(self, request):
        self.offer = request.headers.get("Sec-WebSocket-Protocol")
        ws = web.WebSocketResponse(protocols=self.protocols)
        await ws.prepare(request)
        async for msg in ws:
            self.received.append((msg.type.name, msg.data))
            if self.reply is None:
                continue
            if isinstance(self.reply, str):
                await ws.send_str(self.reply)
            elif len(self.received) == 1:
                await ws.send_bytes(self.reply)
                if self.reply == REPLY:
                    await ws.ping()
                    await ws.send_bytes(self.features)
            else:
                await ws.send_bytes(self.closed)
        return ws

    async def test_cli(self):
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "kilo.xmpp", self.url, "--domain", "example.org",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate()
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn(b'from="example.org"', out)
        self.assertIn(b"PLAIN", out)
        self.assertEqual(self.offer, "xmpp-exi2")
        self.assertEqual(self.received, [("BINARY", OPEN), ("BINARY", CLOSE)])

    async def test_no_subprotocol(self):
        self.protocols = []
        with self.assertRaisesRegex(ProtocolError, "did not select"):
            await probe(self.url, "example.org")
        self.assertEqual(self.received, [])

    async def test_bad_reply(self):
        for reply in ("<open/>", b"", REPLY[:-1], REPLY + FEATURES,
                      b"\x91" + FEATURES, b"\x91\x12\x01\xff"):
            with self.subTest(reply=reply), self.assertRaises(ProtocolError):
                self.received.clear()
                self.reply = reply
                await probe(self.url, "example.org")

    async def test_wrong_domain(self):
        with self.assertRaisesRegex(ProtocolError, "from"):
            await probe(self.url, "different.example")

    async def test_wrong_features_or_close(self):
        self.features = CLOSED
        with self.assertRaisesRegex(ProtocolError, "features"):
            await probe(self.url, "example.org")
        self.received.clear()
        self.features = FEATURES
        self.closed = FEATURES
        with self.assertRaisesRegex(ProtocolError, "close"):
            await probe(self.url, "example.org")

    async def test_timeout(self):
        self.reply = None
        with self.assertRaises(TimeoutError):
            await probe(self.url, "example.org", timeout=0.2)
