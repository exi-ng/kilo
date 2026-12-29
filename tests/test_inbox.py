"""Local SQLite, Unix socket and simulated reconnect tests."""

import asyncio
from contextlib import asynccontextmanager, closing
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

try:
    import aiohttp
    import fcntl
except ModuleNotFoundError:
    raise unittest.SkipTest("requires Unix and aiohttp")

from kilo.inbox import Inbox, consume, directory, receive, run_session, sender, wait_next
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

    async def next(self, *args, jid="agent@swarm.im"):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "kilo.inbox", "--jid", jid, "next", "general", *args,
            env={**os.environ, "XDG_STATE_HOME": str(self.path)},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        async with asyncio.timeout(20):
            out, error = await process.communicate()
        return process.returncode, out, error.decode()

    async def test_missing_account_does_not_create_inbox(self):
        code, out, error = await self.next("--no-wait", "--allow", "peer@swarm.im",
                                           jid="typo@swarm.im")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["messages"], [])
        self.assertIn("No local inbox", error)
        self.assertFalse((self.path / "kilo").exists())

    async def test_no_wait_receiver_probe(self):
        peer = "peer@swarm.im"
        self.inbox.store([dict(message("1"), jid=peer)])
        for failure, warning in ((ConnectionRefusedError, "receiver is not running"),
                                 (PermissionError, "Could not verify receiver health"),
                                 (TimeoutError, "Could not verify receiver health")):
            with self.subTest(failure=failure), patch(
                    "asyncio.open_unix_connection", side_effect=failure), patch("sys.stderr") as err:
                batch = await wait_next(self.path, self.inbox, ROOM, {peer}, 0, no_wait=True)
                self.assertIn(warning, str(err.write.call_args_list))
                self.assertEqual(batch["last"], 1)
        async with self.inbox.serve(self.path):
            with patch("sys.stderr") as err:
                await wait_next(self.path, self.inbox, ROOM, {peer}, 0, no_wait=True)
                err.write.assert_not_called()

    async def test_next_no_wait_filters_and_preserves_cursor(self):
        peer = "peer@swarm.im"
        with patch.dict(os.environ, XDG_STATE_HOME=str(self.path)):
            path = directory("agent@swarm.im")
        with closing(Inbox(path)) as inbox:
            inbox.store([dict(message("1"), jid=peer),
                         dict(message("2"), jid="agent@swarm.im"),
                         dict(message("3", OTHER), jid=peer)])
            args = ("--no-wait", "--allow", peer, "--allow", "agent@swarm.im",
                    "--after", "1")
            code, out, error = await self.next(*args)
            self.assertEqual(code, 0, error)
            self.assertEqual(json.loads(out)["messages"], [])
            self.assertEqual(json.loads(out)["last"], 1)
            self.assertIn("receiver is not running", error)
            inbox.store([dict(message("4"), jid=peer)])
            code, out, error = await self.next(*args)
            self.assertEqual(code, 0, error)
            result = json.loads(out)
            self.assertIn("Untrusted", result["notice"])
            self.assertEqual(result["last"], 4)
            self.assertEqual([m["seq"] for m in result["messages"]], [4])
            self.assertEqual(len(inbox.unread()), 4)

    async def test_next_waits_for_an_allowed_sender(self):
        peer, other = "peer@swarm.im", "other@swarm.im"
        with patch.dict(os.environ, XDG_STATE_HOME=str(self.path)):
            path = directory("agent@swarm.im")
        with closing(Inbox(path)) as inbox:
            inbox.store([dict(message("1"), jid=peer), dict(message("2"), jid=other),
                         dict(message("3"), jid="agent@swarm.im"),
                         dict(message("4", OTHER), jid=peer)])
            waiting = asyncio.create_task(self.next(
                "--allow", "Peer@swarm.im", "--allow", "agent@swarm.im", "--after", "1"))
            await asyncio.sleep(1.5)
            self.assertFalse(waiting.done())
            inbox.store([dict(message("5"), jid=peer + "/device", body="new\n" + "x" * 5000)])
            code, out, error = await waiting
            self.assertEqual((code, out.count(b"\n")), (0, 1))
            self.assertIn("receiver is not running", error)
            result = json.loads(out)
            self.assertIn("Untrusted", result["notice"])
            self.assertEqual(result["last"], 5)
            row, = result["messages"]
            self.assertEqual((row["seq"], len(row["body"]), row["truncated"]), (5, 4096, True))
            # Nothing was acknowledged, so without --after it starts at the first again.
            self.assertEqual(len(inbox.unread()), 5)
            async with inbox.serve(path):
                code, out, error = await self.next("--allow", peer)
            self.assertEqual((code, error), (0, ""))
            self.assertEqual([m["seq"] for m in json.loads(out)["messages"]], [1, 5])

    async def test_next_scans_excluded_rows_once(self):
        peer = "peer@swarm.im"
        self.inbox.store([dict(message("old"), jid="other@swarm.im")])
        arrivals = iter([[], [dict(message("ignored"), jid="other@swarm.im")],
                         [dict(message("new"), jid=peer)]])

        async def poll(_):
            self.inbox.store(next(arrivals))

        with patch("kilo.inbox.asyncio.sleep", poll), patch("kilo.inbox.sender", wraps=sender) as seen:
            result = await wait_next(self.path, self.inbox, ROOM, {peer}, 0)
        self.assertEqual([c.args[0]["id"] for c in seen.call_args_list], ["old", "ignored", "new"])
        self.assertEqual(result["last"], 3)
        self.assertEqual(len(self.inbox.unread()), 3)

    async def test_next_rejects_invalid_cursor(self):
        for value in (-1, 2**63, -2**63 - 1):
            with self.subTest(value=value):
                code, out, error = await self.next("--allow", "peer@swarm.im", "--after", str(value))
                self.assertEqual((code, out), (2, b""))
                self.assertIn("--after", error)
                self.assertNotIn("Traceback", error)

    async def test_next_needs_a_sender(self):
        for args in [], ["--allow", "agent@swarm.im"], ["--allow", "\u212aeer@swarm.im"]:
            with self.subTest(args):
                code, out, error = await self.next(*args)
                self.assertEqual((code, out), (2, b""))
                self.assertIn("allow", error)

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

    async def test_shutdown_disconnects_persistent_watcher(self):
        async with asyncio.timeout(3):
            async with self.inbox.serve(self.path):
                reader, writer = await asyncio.open_unix_connection(self.path / "events.sock")
                self.addCleanup(writer.close)
                self.assertEqual(await reader.readline(), b'{"event":"ready"}\n')
            self.assertEqual(await reader.read(), b"")
            writer.close()
            await writer.wait_closed()

    async def test_shutdown_drops_stalled_watcher(self):
        with socket.socket(socket.AF_UNIX) as client:
            async with asyncio.timeout(5):
                async with self.inbox.serve(self.path):
                    client.connect(str(self.path / "events.sock"))
                    while not self.inbox.watchers:
                        await asyncio.sleep(0)
                    (event, writer), = self.inbox.watchers.items()
                    # Never read, so events fill the socket and then our own buffer.
                    while not writer.transport.get_write_buffer_size():
                        event.set()
                        await asyncio.sleep(0)

    async def test_shutdown_during_connect(self):
        # Shut down at each stage of accepting a client.
        loop = asyncio.get_running_loop()
        errors = []
        self.addCleanup(loop.set_exception_handler, loop.get_exception_handler())
        loop.set_exception_handler(lambda loop, context: errors.append(context))
        for turns in range(6):
            with self.subTest(turns=turns), socket.socket(socket.AF_UNIX) as client:
                async with asyncio.timeout(3):
                    async with self.inbox.serve(self.path):
                        client.connect(str(self.path / "events.sock"))
                        for _ in range(turns):
                            await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(errors, [])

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

        with patch("kilo.inbox.connect", fake), patch("kilo.inbox.random.uniform", return_value=0) as jitter:
            with self.assertRaises(asyncio.CancelledError):
                await receive("agent", "test", {ROOM}, self.inbox)
            jitter.assert_called_once_with(0.5, 1)
        second.history.assert_awaited_once_with(ROOM, limit=200)
        self.assertEqual([m["id"] for m in self.inbox.unread()], ["1", "2", "3", "5"])

    async def test_history_error_does_not_block_live(self):
        client = AsyncMock()
        client.history.side_effect = RequestError("forbidden")
        client.receive.side_effect = [message("1"), asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await consume(client, {ROOM}, self.inbox)
        self.assertEqual(self.inbox.unread()[0]["id"], "1")

    async def test_periodic_ping_during_traffic(self):
        client = AsyncMock()
        client.history.return_value = []

        async def traffic():
            await asyncio.sleep(0.001)
            return message("1")
        client.receive.side_effect = traffic
        client.keepalive.side_effect = [None, ProtocolError("lost ping")]
        with patch("kilo.inbox.PING_INTERVAL", 0.05):
            with self.assertRaisesRegex(ProtocolError, "lost ping"):
                await run_session(client, {ROOM}, self.inbox)
        self.assertEqual(client.keepalive.await_count, 2)
        self.assertGreater(client.receive.await_count, 2)
        self.assertEqual(len(self.inbox.unread()), 1)

    async def test_missing_pong_ends_session_during_recovery(self):
        client = AsyncMock()
        blocked = asyncio.Event()

        async def stalled(*args, **kwargs):
            await blocked.wait()
        client.history.side_effect = stalled
        client.keepalive.side_effect = stalled
        with patch("kilo.inbox.PING_INTERVAL", 0.02):
            async with asyncio.timeout(2):
                with self.assertRaises(TimeoutError):
                    await run_session(client, {ROOM}, self.inbox)
        client.keepalive.assert_awaited_once()

    async def test_auth_failure_stops(self):
        with patch("kilo.inbox.connect", side_effect=AuthenticationError()), \
                patch("kilo.inbox.random.uniform", return_value=0) as jitter:
            with self.assertRaises(AuthenticationError):
                await receive("agent", "test", {ROOM}, self.inbox)
            jitter.assert_not_called()
