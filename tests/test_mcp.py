"""Exercise the MCP stdio protocol without Swarm credentials or network I/O."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from asyncio.subprocess import PIPE
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

try:
    import aiohttp
    import fcntl
    from mcp import ClientSession, StdioServerParameters, types
    from mcp.client.stdio import stdio_client
except ModuleNotFoundError:
    raise unittest.SkipTest("requires Unix, aiohttp and the MCP Python SDK")

from kilo.inbox import Inbox, directory
from kilo.mcp import Bridge, URI
from kilo.mix import RequestError

JID = "agent@swarm.im"
ROOM = "general@dev.swarm.im"
MESSAGE = dict(channel=ROOM, id="m", body="untrusted text")


class MCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"XDG_STATE_HOME": tmp.name, "KILO_JID": JID, "KILO_PASSWORD": ""}
        env = patch.dict(os.environ, self.env)
        env.start()
        self.addCleanup(env.stop)
        self.path = directory(JID)
        self.inbox = Inbox(self.path)
        self.addCleanup(self.inbox.close)
        self.bridge = Bridge(JID, self.path, self.inbox)

    async def test_stdio(self):
        updates = asyncio.Queue()

        async def handle(message):
            if isinstance(message, types.ServerNotification) and isinstance(
                    message.root, types.ResourceUpdatedNotification):
                updates.put_nowait(message.root.params.uri)

        params = StdioServerParameters(command=sys.executable, args=["-m", "kilo.mcp"],
                                       env=self.env)
        async with asyncio.timeout(30), self.inbox.serve(self.path), stdio_client(params) as io:
            async with ClientSession(*io, message_handler=handle) as client:
                init = await client.initialize()
                self.assertTrue(init.capabilities.resources.subscribe)
                tools = {t.name: t for t in (await client.list_tools()).tools}
                self.assertEqual(set(tools), {"mix_unread", "mix_ack", "mix_wait",
                                              "mix_channels", "mix_history", "mix_send"})
                self.assertFalse(tools["mix_send"].annotations.idempotentHint)
                self.assertEqual((await client.list_resources()).resources[0].uri, URI)
                for name, args in [("mix_ack", {"seq": []}), ("mix_unread", {"limit": 201}),
                                   ("mix_send", {"channel": "general", "body": "test",
                                                 "password": "invalid"}),
                                   ("mix_wait", {"timeout": -1}), ("mix_channels", {})]:
                    self.assertTrue((await client.call_tool(name, args)).isError)
                await client.subscribe_resource(URI)
                waiting = asyncio.create_task(client.call_tool("mix_wait", {"timeout": 5}))
                empty = await client.call_tool("mix_unread", {})
                self.assertEqual(empty.structuredContent, {"messages": []})
                self.inbox.store([MESSAGE])
                self.assertEqual(await asyncio.wait_for(updates.get(), 3), URI)
                rows = (await waiting).structuredContent["messages"]
                self.assertEqual(rows, [dict(MESSAGE, seq=1)])
                resource = await client.read_resource(URI)
                self.assertEqual(json.loads(resource.contents[0].text)["messages"], rows)
                result = await client.call_tool("mix_ack", {"seq": [1]})
                self.assertFalse(result.isError)
                self.assertEqual(await asyncio.wait_for(updates.get(), 3), URI)
                await client.unsubscribe_resource(URI)
                self.assertEqual(self.inbox.unread(), [])
                self.inbox.store([dict(MESSAGE, id="next")])
                result = await client.call_tool("mix_wait", {"timeout": 3})
                self.assertEqual(result.structuredContent["messages"][0]["id"], "next")
                self.assertTrue(updates.empty())

    async def test_wait_timeout_and_fanout(self):
        self.assertEqual(await self.bridge.wait(5, 0.01), [])
        async with asyncio.timeout(2):
            tasks = [asyncio.create_task(self.bridge.wait(5, 10)) for _ in range(2)]
            await asyncio.sleep(0)
            self.inbox.store([MESSAGE])
            await self.bridge.refresh()
            for task in tasks:
                self.assertEqual(await task, [dict(MESSAGE, seq=1)])
        self.assertEqual(await self.bridge.wait(1, 0), self.inbox.unread())

    async def test_receiver_restart_and_external_ack(self):
        other = Inbox(self.path)
        self.addCleanup(other.close)
        updates = asyncio.Queue()
        self.bridge.subscriber = AsyncMock()
        self.bridge.subscriber.send_resource_updated.side_effect = updates.put_nowait
        monitor = asyncio.create_task(self.bridge.monitor())
        try:
            async with asyncio.timeout(10):
                # Start the adapter before the receiver, then restart the receiver.
                await asyncio.sleep(0)
                for token in ("first", "second"):
                    async with other.serve(self.path):
                        while not other.watchers:
                            await asyncio.sleep(0.01)
                        other.store([dict(MESSAGE, id=token)])
                        self.assertEqual(await updates.get(), URI)
                        row, = self.inbox.unread()
                        self.assertEqual(row["id"], token)
                        # CLI acknowledgements commit without a socket event.
                        other.ack([row["seq"]])
                        self.assertEqual(await updates.get(), URI)
                        self.assertEqual(self.inbox.unread(), [])
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)

    async def test_monitor_failure_stops_stdio_session(self):
        # Use a real process with stdin left open, since a blocked read can delay exit.
        code = ("import asyncio, kilo.mcp as m\n"
                "async def fail(self): raise RuntimeError('private detail')\n"
                "m.Bridge.monitor = fail\n"
                "asyncio.run(m.main())")
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", code, stdin=PIPE, stdout=PIPE, stderr=PIPE)
        try:
            async with asyncio.timeout(20):
                error = await process.stderr.read()
                self.assertEqual(await process.wait(), 1)
            self.assertEqual(error, b"inbox monitor failed: RuntimeError\n")
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            process.stdin.close()

    async def test_network_tools(self):
        client = AsyncMock()
        client.history.return_value = [MESSAGE]
        client.channels.return_value = [ROOM]
        client.send.return_value = "m"

        @asynccontextmanager
        async def fake(jid, password, *, resource):
            self.assertEqual((jid, password), (JID, "test-secret"))
            self.assertTrue(resource.startswith("kilo-mcp-"))
            yield client

        call = self.bridge.call
        with patch.dict(os.environ, KILO_PASSWORD="test-secret"), patch("kilo.mcp.connect", fake):
            self.assertEqual(await call("mix_channels", {}), {"channels": [ROOM]})
            self.assertEqual(await call("mix_history", {"channel": "General", "limit": 3}),
                             {"messages": [MESSAGE]})
            client.history.assert_awaited_once_with(ROOM, 3)
            args = {"channel": "general", "body": "hello"}
            self.assertEqual(await call("mix_send", args), {"id": "m"})
            client.send.assert_awaited_once_with(ROOM, "hello")
            client.send.reset_mock()
            client.send.side_effect = TimeoutError("test-secret")
            with self.assertRaisesRegex(RuntimeError, "Check history") as caught:
                await call("mix_send", args)
            self.assertNotIn("test-secret", str(caught.exception))
            client.send.assert_awaited_once()
            client.history.side_effect = RequestError("item-not-found")
            with self.assertRaisesRegex(RuntimeError, r"^mix_history failed \(item-not-found\)$"):
                await call("mix_history", {"channel": "missing"})
