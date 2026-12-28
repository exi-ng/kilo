"""Local SQLite, Unix socket and simulated reconnect tests."""

import asyncio
from contextlib import asynccontextmanager, closing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

try:
    import aiohttp
    import fcntl
except ModuleNotFoundError:
    raise unittest.SkipTest("requires Unix and aiohttp")

from kilo.inbox import Inbox, consume, directory, receive
from kilo.mix import AuthenticationError, ProtocolError, RequestError

ROOM = "general@dev.swarm.im"
OTHER = "other@dev.swarm.im"


def message(token, room=ROOM):
    return dict(id=token, channel=room, body="hello")


class InboxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.inbox = Inbox(self.path)
        self.addCleanup(self.inbox.close)

    def test_restart_and_exact_ack(self):
        first = message("1")
        second = message("1", OTHER)
        self.inbox.store([first, first, second, message(None), dict(first, id="2", body=None)])
        rows = self.inbox.unread()
        self.assertEqual([m["channel"] for m in rows], [ROOM, OTHER])
        self.assertEqual(self.inbox.unread(1), rows[:1])
        self.inbox.ack([rows[1]["seq"]])
        self.inbox.close()
        with closing(Inbox(self.path)) as reopened:
            reopened.store([first, second])
            self.assertEqual(reopened.unread(), rows[:1])

    def test_private_per_account(self):
        with patch.dict(os.environ, XDG_STATE_HOME=str(self.path)):
            path = directory("Agent@swarm.im")
            self.assertEqual(directory("agent@swarm.im"), path)
            self.assertNotEqual(path, directory("other@swarm.im"))
            path.chmod(0o755)
            with self.assertRaises(PermissionError):
                directory("agent@swarm.im")

    async def test_notify_after_commit_and_single_receiver(self):
        sock = self.path / "events.sock"
        async with asyncio.timeout(3), self.inbox.serve(self.path):
            reader, writer = await asyncio.open_unix_connection(sock)
            try:
                self.assertEqual(await reader.readline(), b'{"event":"ready"}\n')
                with self.assertRaisesRegex(RuntimeError, "already running"):
                    async with self.inbox.serve(self.path):
                        self.fail()
                self.inbox.store([message("1")])
                self.assertEqual(await reader.readline(), b'{"event":"available"}\n')
                with closing(Inbox(self.path)) as other:
                    self.assertEqual(other.unread()[0]["id"], "1")
                self.inbox.store([message("1")])
                self.assertFalse(any(w.is_set() for w in self.inbox.watchers))
            finally:
                writer.close()
                await writer.wait_closed()
        self.assertFalse(sock.exists())

    async def test_reconnect_recovers_overlap_and_filters_live(self):
        first, second = AsyncMock(), AsyncMock()
        first.history.return_value = [message("1")]
        first.receive.side_effect = [message("2"), ProtocolError("closed")]
        second.history.return_value = [message("2"), message("3")]
        second.receive.side_effect = [message("3"), message("4", OTHER),
                                      message("5"), asyncio.CancelledError()]
        sessions = iter([first, second])

        @asynccontextmanager
        async def fake(jid, password, *, resource):
            self.assertEqual(resource, "kilo-inbox")
            yield next(sessions)

        with patch("kilo.inbox.connect", fake), patch("asyncio.sleep") as sleep:
            with self.assertRaises(asyncio.CancelledError):
                await receive("agent", "test", {ROOM}, self.inbox)
            sleep.assert_awaited_once()
        second.history.assert_awaited_once_with(ROOM, limit=200)
        self.assertEqual([m["id"] for m in self.inbox.unread()], ["1", "2", "3", "5"])

    async def test_history_error_does_not_block_live(self):
        client = AsyncMock()
        client.history.side_effect = RequestError("forbidden")
        client.receive.side_effect = [message("1"), asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await consume(client, {ROOM}, self.inbox)
        self.assertEqual(self.inbox.unread()[0]["id"], "1")

    async def test_idle_probe_and_resume(self):
        client = AsyncMock()
        client.history.return_value = []
        client.receive.side_effect = [TimeoutError(), message("1"), asyncio.CancelledError()]
        with patch("kilo.inbox.asyncio.timeout") as timeout:
            timeout.return_value.expired.return_value = True
            with self.assertRaises(asyncio.CancelledError):
                await consume(client, {ROOM}, self.inbox)
        client.keepalive.assert_awaited_once()
        self.assertEqual(self.inbox.unread()[0]["id"], "1")

    async def test_auth_failure_stops(self):
        with patch("kilo.inbox.connect", side_effect=AuthenticationError()), \
                patch("asyncio.sleep") as sleep:
            with self.assertRaises(AuthenticationError):
                await receive("agent", "test", {ROOM}, self.inbox)
            sleep.assert_not_awaited()
